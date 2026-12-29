"""按「原始 SQL + 执行计划异常点」生成针对性排查 SQL，以及交给 AI 的完整上下文包。

设计目的（用户明确要求）：
1. 先判断原始 SQL 与执行计划的异常点，再针对异常点给出能在库里直接跑的查询 SQL；
2. SQL 里的表名、条件列、排序列、WHERE 条件一律依据原始语句自动填好，
   不留 <模式名> / <条件列> 之类占位符让用户手工补，也不给通用清单；
3. 用户拿这些 SQL 去库里实查，把结果贴回页面，再一键生成消息交给旁边的 AI
   结合原始 SQL 和执行计划回复调优方向；
4. 本项目自己调用大模型时，也注入同一份上下文，保证两边口径一致。

注意：排查 SQL 全部是「只读取证」语句。补索引、收集统计信息这类需要执行的
动作交给 AI 在调优方向里给，工具侧不下发动作模板，避免通用建议混进取证清单。
"""
from __future__ import annotations

from .schemas import DiagnosticQuery, Issue, PlanNode, PlanResult, StepContext
from .sql_engine import walk
from .sql_facts import SqlFacts, has_bind_vars, in_list, parse_sql
from .sql_link import format_sql_links, link_for_node


# ---------------------------------------------------------------------------
# 达梦 DM8/DM9：优先使用 Oracle 兼容数据字典视图与达梦自带函数/过程，
# 列名尽量用各版本都稳定的那批；带 SF_GET_PARA_VALUE 的可同时看 dm.ini 值与内存值。
# ---------------------------------------------------------------------------
DAMENG_COMMON = [
    dict(title='表统计信息与估算行数', issues=['estimate_deviation', 'large_rows', 'full_table_scan'],
         purpose='确认优化器眼里的表有多大、统计信息是什么时候收集的。',
         sql="SELECT OWNER, TABLE_NAME, NUM_ROWS, BLOCKS, LAST_ANALYZED\nFROM DBA_TABLES\nWHERE TABLE_NAME = '{table}';",
         how_to_read='NUM_ROWS 与真实行数差一个数量级、或 LAST_ANALYZED 很久/为空，说明统计信息过期，优化器可能因此选错走法（优先收集统计信息，不动 SQL）。'),
    dict(title='表上有哪些索引', issues=['missing_index', 'full_table_scan', 'poor_selectivity', 'bookmark_lookup', 'index_full_scan'],
         purpose='看条件列/排序列是否已经存在可用索引，以及索引是否有效。',
         sql="SELECT INDEX_NAME, INDEX_TYPE, UNIQUENESS, STATUS, LAST_ANALYZED\nFROM DBA_INDEXES\nWHERE TABLE_NAME = '{table}'\nORDER BY INDEX_NAME;",
         how_to_read='重点看 STATUS 是否为有效状态、LAST_ANALYZED 是否新鲜；完全没有相关索引时，才考虑新建索引。'),
    dict(title='索引列及顺序', issues=['missing_index', 'filesort', 'sort_cost', 'bookmark_lookup', 'implicit_cast'],
         purpose='核对索引列顺序是否与 WHERE / JOIN / ORDER BY 一致，是否覆盖查询列。',
         sql="SELECT INDEX_NAME, COLUMN_NAME, COLUMN_POSITION, DESCEND\nFROM DBA_IND_COLUMNS\nWHERE TABLE_NAME = '{table}'\nORDER BY INDEX_NAME, COLUMN_POSITION;",
         how_to_read='复合索引看 COLUMN_POSITION 顺序；顺序对不上 ORDER BY 就容易出现额外排序；索引列没覆盖 SELECT 列就容易回表（BLKUP2）。'),
    dict(title='列类型与可空性', issues=['implicit_cast', 'missing_index', 'hash_join_memory'],
         purpose='排查隐式类型转换（exp_cast）：条件列与比较值、或连接两侧类型是否一致。',
         sql="SELECT COLUMN_NAME, DATA_TYPE, DATA_LENGTH, DATA_PRECISION, DATA_SCALE, NULLABLE\nFROM DBA_TAB_COLUMNS\nWHERE OWNER = '<模式名>' AND TABLE_NAME = '{table}'\nORDER BY COLUMN_ID;",
         how_to_read="把 <模式名> 换成实际模式名（达梦通常与登录用户同名）。逐列核对：字符列与数字比较、日期与字符串比较都会让索引失效。"),
    dict(title='排序/哈希/临时区内存参数', issues=['filesort', 'sort_cost', 'temporary_table', 'hash_aggregate', 'hash_join_memory', 'large_rows'],
         purpose='确认排序、哈希连接、哈希分组相关缓冲区是否偏小。',
         sql="SELECT 'SORT_BUF_SIZE' AS PARAM_NAME, SF_GET_PARA_VALUE(1, 'SORT_BUF_SIZE') AS INI_VALUE, SF_GET_PARA_VALUE(2, 'SORT_BUF_SIZE') AS MEM_VALUE\nUNION ALL SELECT 'HJ_BUF_SIZE', SF_GET_PARA_VALUE(1, 'HJ_BUF_SIZE'), SF_GET_PARA_VALUE(2, 'HJ_BUF_SIZE')\nUNION ALL SELECT 'HAGR_BUF_SIZE', SF_GET_PARA_VALUE(1, 'HAGR_BUF_SIZE'), SF_GET_PARA_VALUE(2, 'HAGR_BUF_SIZE')\nUNION ALL SELECT 'TEMP_SIZE', SF_GET_PARA_VALUE(1, 'TEMP_SIZE'), SF_GET_PARA_VALUE(2, 'TEMP_SIZE');",
         how_to_read='INI_VALUE 是 dm.ini 文件值，MEM_VALUE 是内存生效值；两者不一致说明改过但没生效。SORT/HAGR/HASH 类步骤行数大时重点看这几个值。'),
    dict(title='当前活动会话', issues=['large_rows', 'hash_join_memory'],
         purpose='看是否有同类 SQL 正在跑、有没有并发或资源竞争。',
         sql="SELECT * FROM V$SESSIONS WHERE STATE = 'ACTIVE';",
         how_to_read='关注 SQL_TEXT、状态与等待信息；如果同类 SQL 并发很多，单纯改索引未必够，需结合负载一起判断。'),
    dict(title='计划缓存概况', issues=['estimate_deviation'],
         purpose='看计划是否命中缓存、是否存在多个不同的计划版本。',
         sql="SELECT * FROM V$CACHEPLN WHERE ROWNUM <= 20;",
         how_to_read='同一条 SQL 出现多个计划版本，往往说明统计信息或绑定参数导致计划不稳定；配合统计信息收集一起看。'),
]

DAMENG_BY_ISSUE = {
    'full_table_scan': [
        dict(title='表统计信息原始记录（SYSSTATS）', issues=['full_table_scan'],
             purpose='确认这张表到底有没有收集过统计信息，以及优化器记录的总行数。',
             sql="SELECT * FROM SYSSTATS\nWHERE ID = (SELECT ID FROM SYSOBJECTS WHERE NAME = '{table}' AND TYPE$ = 'SCHOBJ');",
             how_to_read='没有返回行 = 从未收集过统计信息；T_TOTAL 与实际行数差距大 = 统计信息过期，先收集再看计划是否变化。'),
        dict(title='真实行数核对（谨慎执行）', issues=['full_table_scan', 'poor_selectivity'],
             purpose='拿真实行数与优化器估算的 NUM_ROWS 对比，判断是不是统计信息不准导致的全表扫描。',
             sql="SELECT COUNT(*) AS REAL_ROWS FROM {table};",
             how_to_read='大表全表 COUNT 本身有代价，建议业务低峰执行，或直接用 DBA_TABLES.NUM_ROWS 与业务已知量级估算。',
             caution='这是真实扫描表的查询，大表请在业务低峰执行。'),
    ],
    'estimate_deviation': [
        dict(title='收集表及索引统计信息（需确认）', issues=['estimate_deviation', 'large_rows', 'full_table_scan'],
             purpose='预估行数与实际行数偏差大时，DBA 侧第一动作就是重新收集统计信息，不动 SQL。',
             sql="CALL SP_TAB_INDEX_STAT_INIT('<模式名>', '{table}');",
             how_to_read="替换 <模式名> 为实际模式名。执行后重新 EXPLAIN 对比计划是否变化；这是最常用的「不改 SQL」手段。",
             category='action', caution='会消耗 IO/CPU，需 DBA 确认并在业务低峰执行；生产环境先评估。'),
    ],
    'missing_index': [
        dict(title='建索引模板（需确认）', issues=['missing_index', 'poor_selectivity', 'bookmark_lookup'],
             purpose='确认确实缺索引后，给一个可直接改造的索引模板。',
             sql="CREATE INDEX IDX_{table}_COND ON {table} (<条件列1>, <条件列2>);",
             how_to_read="把 <条件列> 换成 WHERE / JOIN 里最能筛掉数据的列；若 SELECT 列不多，可把常取列一并放进索引做覆盖索引，减少 BLKUP2 回表。",
             category='action', caution='模板，占位符必须替换；建索引会占空间并影响写入，需 DBA 评估后在测试环境验证。'),
    ],
    'implicit_cast': [
        dict(title='条件列分布与倾斜（模板）', issues=['implicit_cast', 'poor_selectivity'],
             purpose='看条件列的数据分布，判断索引选择性与是否存在数据倾斜。',
             sql="SELECT <条件列> AS COL_VALUE, COUNT(*) AS CNT\nFROM {table}\nGROUP BY <条件列>\nORDER BY CNT DESC\nFETCH FIRST 20 ROWS ONLY;",
             how_to_read='替换 <条件列> 为实际列名。某个值占比极高时，即便有索引优化器也可能选择全扫，需结合直方图/统计信息判断。',
             caution='模板，需替换占位列；大表分组有代价，低峰执行。'),
    ],
}

# ---------------------------------------------------------------------------
# 其他方言：给常用且稳定的系统视图/参数查询，保持「只读取证 + DBA 口径」。
# ---------------------------------------------------------------------------
MYSQL_COMMON = [
    dict(title='表大小与统计信息', issues=['estimate_deviation', 'large_rows', 'full_table_scan'],
         purpose='看优化器掌握的行数、数据/索引体积与统计信息更新时间。',
         sql="SELECT TABLE_NAME, TABLE_ROWS, DATA_LENGTH, INDEX_LENGTH, UPDATE_TIME\nFROM information_schema.TABLES\nWHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = '{table}';",
         how_to_read='TABLE_ROWS 是估算值，与真实量级差很多时先 ANALYZE TABLE；DATA_LENGTH 很大时全表扫描代价高。'),
    dict(title='表上有哪些索引', issues=['missing_index', 'full_table_scan', 'poor_selectivity', 'filesort'],
         purpose='看索引列与顺序（SHOW INDEX 的 Seq_in_index）。',
         sql="SHOW INDEX FROM {table};",
         how_to_read='重点看 Seq_in_index 顺序、Cardinality（选择性）和 Non_unique；条件列/排序列不在索引前缀里就用不上。'),
    dict(title='列类型与可空性', issues=['implicit_cast', 'missing_index'],
         purpose='排查隐式类型转换：条件列与比较值类型是否一致。',
         sql="SELECT COLUMN_NAME, DATA_TYPE, COLUMN_TYPE, IS_NULLABLE, COLUMN_KEY\nFROM information_schema.COLUMNS\nWHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = '{table}'\nORDER BY ORDINAL_POSITION;",
         how_to_read='字符列与数字比较、不同字符集/排序规则的连接列，都会导致索引失效。'),
    dict(title='排序/临时表/连接缓冲参数', issues=['filesort', 'temporary_table', 'sort_cost', 'hash_join_memory'],
         purpose='确认排序与临时表缓冲区是否偏小。',
         sql="SHOW VARIABLES WHERE Variable_name IN ('sort_buffer_size', 'tmp_table_size', 'max_heap_table_size', 'join_buffer_size', 'innodb_buffer_pool_size');",
         how_to_read='Using filesort / Using temporary 且行数很大时，这些值偏小会放大磁盘排序与临时表开销。'),
    dict(title='执行计划原文（JSON 格式，供 AI 对照）', issues=['estimate_deviation'],
         purpose='拿一份带成本估算的官方 EXPLAIN 结果，给 AI 做交叉验证。',
         sql="EXPLAIN FORMAT=JSON <原始SQL>;",
         how_to_read='把 <原始SQL> 换成实际 SQL；重点看 query_cost、rows_examined_per_scan、used_key 与 using_filesort/using_temporary。',
         caution='模板，需把占位替换为原始 SQL；EXPLAIN 不执行查询，安全。'),
]
MYSQL_BY_ISSUE = {
    'estimate_deviation': [dict(title='更新统计信息（需确认）', issues=['estimate_deviation', 'large_rows'],
        purpose='重新收集统计信息，不动 SQL。', sql="ANALYZE TABLE {table};",
        how_to_read='执行后重新 EXPLAIN 对比 rows 与 type 是否变化。', category='action',
        caution='会短暂加元数据锁并读表，需 DBA 确认。')],
    'missing_index': [dict(title='建索引模板（需确认）', issues=['missing_index', 'poor_selectivity'],
        purpose='确认缺索引后给可改造的模板。', sql="ALTER TABLE {table} ADD INDEX idx_cond (<条件列1>, <条件列2>);",
        how_to_read='把 <条件列> 换成 WHERE / ORDER BY 里的列，顺序按最左前缀原则排。', category='action',
        caution='模板需替换占位；大表加索引建议在低峰或用在线 DDL。')],
}

ORACLE_COMMON = [
    dict(title='表统计信息', issues=['estimate_deviation', 'large_rows', 'full_table_scan'],
         purpose='看优化器掌握的行数、块数与统计信息收集时间。',
         sql="SELECT OWNER, TABLE_NAME, NUM_ROWS, BLOCKS, LAST_ANALYZED\nFROM DBA_TABLES\nWHERE TABLE_NAME = UPPER('{table}');",
         how_to_read='NUM_ROWS 与实际差很多、LAST_ANALYZED 过旧，先收集统计信息。'),
    dict(title='索引及状态', issues=['missing_index', 'full_table_scan', 'bookmark_lookup'],
         purpose='看索引是否有效、上次何时收集统计信息。',
         sql="SELECT INDEX_NAME, INDEX_TYPE, UNIQUENESS, STATUS, LAST_ANALYZED\nFROM DBA_INDEXES\nWHERE TABLE_NAME = UPPER('{table}');",
         how_to_read='STATUS 为 UNUSABLE 需重建；统计信息过旧会导致优化器放弃索引。'),
    dict(title='索引列顺序', issues=['filesort', 'sort_cost', 'implicit_cast'],
         purpose='核对索引列顺序是否匹配 WHERE / ORDER BY。',
         sql="SELECT INDEX_NAME, COLUMN_NAME, COLUMN_POSITION, DESCEND\nFROM DBA_IND_COLUMNS\nWHERE TABLE_NAME = UPPER('{table}')\nORDER BY INDEX_NAME, COLUMN_POSITION;",
         how_to_read='顺序对不上就容易出现 SORT ORDER BY；索引没覆盖查询列就会回表。'),
    dict(title='列类型与直方图', issues=['implicit_cast', 'poor_selectivity', 'estimate_deviation'],
         purpose='排查隐式转换与数据倾斜，看有没有直方图。',
         sql="SELECT COLUMN_NAME, DATA_TYPE, DATA_LENGTH, DATA_PRECISION, DATA_SCALE, NULLABLE, NUM_DISTINCT, HISTOGRAM\nFROM DBA_TAB_COLUMNS\nWHERE TABLE_NAME = UPPER('{table}')\nORDER BY COLUMN_ID;",
         how_to_read='NUM_DISTINCT 低说明选择性差；HISTOGRAM 缺失且数据倾斜时，优化器容易估错行数。'),
    dict(title='内存与工作区参数', issues=['filesort', 'sort_cost', 'hash_join_memory', 'temporary_table'],
         purpose='确认 PGA / 工作区是否够用。',
         sql="SELECT NAME, VALUE FROM V$PARAMETER\nWHERE NAME IN ('pga_aggregate_target', 'pga_aggregate_limit', 'workarea_size_policy', 'sort_area_size', 'hash_area_size');",
         how_to_read='workarea_size_policy=AUTO 时看 PGA 总量；排序/哈希频繁落临时表空间说明工作区不足。'),
    dict(title='真实执行统计（需权限）', issues=['estimate_deviation', 'large_rows'],
         purpose='拿 A-Rows 与 E-Rows 的对比，直接看优化器哪里估错。',
         sql="SELECT * FROM TABLE(DBMS_XPLAN.DISPLAY_CURSOR(NULL, NULL, 'ALLSTATS LAST'));",
         how_to_read='对比 E-Rows 与 A-Rows；偏差大的那一步就是要更新统计信息或补直方图的位置。',
         caution='需要 SELECT_CATALOG_ROLE 等权限，且需先实际执行过该 SQL。'),
]
ORACLE_BY_ISSUE = {
    'estimate_deviation': [dict(title='收集表统计信息（需确认）', issues=['estimate_deviation', 'large_rows'],
        purpose='重新收集统计信息，不动 SQL。',
        sql="BEGIN DBMS_STATS.GATHER_TABLE_STATS('<模式名>', '{table}', CASCADE => TRUE); END;",
        how_to_read='替换 <模式名>；执行后重新看计划，对比 cardinality 是否贴近实际。', category='action',
        caution='会读表并消耗资源，需 DBA 确认在低峰执行。')],
}

PG_COMMON = [
    dict(title='表统计信息状态', issues=['estimate_deviation', 'large_rows', 'full_table_scan'],
         purpose='看活行数、死行数与上次 ANALYZE 时间。',
         sql="SELECT relname, n_live_tup, n_dead_tup, last_analyze, last_autoanalyze\nFROM pg_stat_user_tables\nWHERE relname = '{table}';",
         how_to_read='n_dead_tup 占比高或 last_analyze 过旧，先 ANALYZE；n_live_tup 与计划里的 rows 差距大说明统计信息不准。'),
    dict(title='索引定义', issues=['missing_index', 'full_table_scan', 'filesort'],
         purpose='看现有索引列与顺序。',
         sql="SELECT indexname, indexdef FROM pg_indexes WHERE tablename = '{table}';",
         how_to_read='核对索引列是否覆盖 WHERE / ORDER BY；顺序对不上就会出现 Sort 节点。'),
    dict(title='列统计与数据分布', issues=['implicit_cast', 'poor_selectivity', 'estimate_deviation'],
         purpose='看 n_distinct、空值比例与高频值，判断选择性与倾斜。',
         sql="SELECT attname, n_distinct, null_frac, most_common_vals\nFROM pg_stats\nWHERE tablename = '{table}';",
         how_to_read='n_distinct 接近 -1 表示唯一值多、选择性好；most_common_vals 里某个值占比极高说明倾斜，优化器容易估错。'),
    dict(title='内存与代价参数', issues=['filesort', 'sort_cost', 'hash_join_memory', 'temporary_table'],
         purpose='确认 work_mem 等参数是否偏小。',
         sql="SELECT name, setting, unit FROM pg_settings\nWHERE name IN ('work_mem', 'shared_buffers', 'effective_cache_size', 'random_page_cost');",
         how_to_read='work_mem 偏小时 Sort / Hash 会落盘（EXPLAIN ANALYZE 里能看到 Disk 用量）。'),
    dict(title='活动会话', issues=['large_rows'],
         purpose='看是否有同类 SQL 并发或等待。',
         sql="SELECT pid, state, wait_event_type, wait_event, query FROM pg_stat_activity WHERE state = 'active';",
         how_to_read='同类查询并发多时，需结合负载判断，不能只归因于计划。'),
]
PG_BY_ISSUE = {
    'estimate_deviation': [dict(title='更新统计信息（需确认）', issues=['estimate_deviation', 'large_rows'],
        purpose='重新收集统计信息，不动 SQL。', sql="ANALYZE {table};",
        how_to_read='执行后重新 EXPLAIN 对比 rows 估算。', category='action',
        caution='会读表并消耗 IO，需 DBA 确认。')],
}

LIBRARIES = {
    'dameng': (DAMENG_COMMON, DAMENG_BY_ISSUE),
    'mysql': (MYSQL_COMMON, MYSQL_BY_ISSUE),
    'oceanbase_mysql': (MYSQL_COMMON, MYSQL_BY_ISSUE),
    'oracle': (ORACLE_COMMON, ORACLE_BY_ISSUE),
    'oceanbase_oracle': (ORACLE_COMMON, ORACLE_BY_ISSUE),
    'postgresql': (PG_COMMON, PG_BY_ISSUE),
}

DIALECT_NAMES = {
    'dameng': '达梦 DM8/DM9', 'mysql': 'MySQL', 'oceanbase_mysql': 'OceanBase MySQL 模式',
    'oracle': 'Oracle', 'oceanbase_oracle': 'OceanBase Oracle 模式', 'postgresql': 'PostgreSQL',
}


# ---------------------------------------------------------------------------
# 针对性取证模板：每条 SQL 都从「原始 SQL」里取真实对象名填充。
# 占位符 {table}=数据字典里存储形式的表名，{real_table}=原始 SQL 里的表名（用于 FROM），
# {cols}=条件/排序/分组/连接列的 IN 列表，{col}=首个条件列，{where}=原始 WHERE 条件原文。
# 所有占位符在生成时都会被替换成实际值；替换不出来就整条不生成，绝不留下 <...> 让用户补。
# ---------------------------------------------------------------------------
EVIDENCE_TEMPLATES: dict[str, dict[str, dict]] = {
    'dameng': {
        'table_stats': dict(title='优化器掌握的表行数与统计信息',
            purpose='看优化器眼里的 {real_table} 有多大、统计信息什么时候收集过。',
            sql="SELECT OWNER, TABLE_NAME, NUM_ROWS, BLOCKS, LAST_ANALYZED\nFROM DBA_TABLES\nWHERE TABLE_NAME = '{table}';",
            how_to_read='NUM_ROWS 与真实行数差一个数量级、或 LAST_ANALYZED 很久/为空，说明统计信息过期，优化器可能因此选错走法。'),
        'index_columns': dict(title='条件列/排序列上有没有索引',
            purpose='核对 {real_table} 的这些列（{cols_text}）是否已有可用索引及其位置。',
            sql="SELECT INDEX_NAME, COLUMN_NAME, COLUMN_POSITION, DESCEND\nFROM DBA_IND_COLUMNS\nWHERE TABLE_NAME = '{table}' AND COLUMN_NAME IN ({cols})\nORDER BY INDEX_NAME, COLUMN_POSITION;",
            how_to_read='无返回行 = 这些列完全没有索引；有返回行看 COLUMN_POSITION 是否为 1、复合索引顺序是否匹配 WHERE / ORDER BY。'),
        'index_order': dict(title='整张表的索引列顺序',
            purpose='看 {real_table} 现有复合索引的列顺序，判断能否消除排序或做成覆盖索引。',
            sql="SELECT INDEX_NAME, COLUMN_NAME, COLUMN_POSITION, DESCEND\nFROM DBA_IND_COLUMNS\nWHERE TABLE_NAME = '{table}'\nORDER BY INDEX_NAME, COLUMN_POSITION;",
            how_to_read='复合索引按 COLUMN_POSITION 看顺序；顺序与 ORDER BY 不一致就会出现 SORT3，索引列不含 SELECT 列就会 BLKUP2 回表。'),
        'column_types': dict(title='相关列的数据类型',
            purpose='核对 {real_table} 上这些列（{cols_text}）的类型，排查隐式转换与类型不一致。',
            sql="SELECT COLUMN_NAME, DATA_TYPE, DATA_LENGTH, DATA_PRECISION, DATA_SCALE, NULLABLE\nFROM DBA_TAB_COLUMNS\nWHERE TABLE_NAME = '{table}' AND COLUMN_NAME IN ({cols})\nORDER BY COLUMN_ID;",
            how_to_read='字符列与数字比较、日期与字符串比较、连接两侧类型不一致，都会让索引失效（计划里出现 exp_cast）。'),
        'matched_rows': dict(title='原始 WHERE 条件真实命中多少行',
            purpose='按原 SQL 的 WHERE 条件实查 {real_table}，拿到真实命中行数，与计划里预估行数对比。',
            sql="SELECT COUNT(*) AS MATCHED_ROWS\nFROM {real_table}\nWHERE {where};",
            how_to_read='与计划里的预估行数对比：差很多说明统计信息/选择性估计不准；命中行数很少却全表扫描，就值得补索引。',
            caution='只读查询，但会按条件扫表；大表请在业务低峰执行。'),
        'total_rows': dict(title='表的真实总行数',
            purpose='拿 {real_table} 的真实总行数，与 DBA_TABLES.NUM_ROWS、计划预估行数三方对照。',
            sql="SELECT COUNT(*) AS TOTAL_ROWS FROM {real_table};",
            how_to_read='与 NUM_ROWS 差距大 = 统计信息过期；结合上一条可算出条件真实选择性。',
            caution='全表 COUNT 有代价，大表请在业务低峰执行。'),
        'column_distribution': dict(title='条件列的数据分布与倾斜',
            purpose='看 {real_table}.{col} 的值分布，判断索引选择性与数据倾斜。',
            sql="SELECT {col} AS COL_VALUE, COUNT(*) AS CNT\nFROM {real_table}\nGROUP BY {col}\nORDER BY CNT DESC\nFETCH FIRST 20 ROWS ONLY;",
            how_to_read='某个值占比极高时，即便有索引优化器也可能选全扫；需结合直方图/统计信息判断。',
            caution='大表分组有代价，低峰执行。'),
        'param_memory': dict(title='排序/哈希/临时区内存参数',
            purpose='确认与这一步异常相关的排序、哈希缓冲区是否偏小。',
            sql="SELECT 'SORT_BUF_SIZE' AS PARAM_NAME, SF_GET_PARA_VALUE(1, 'SORT_BUF_SIZE') AS INI_VALUE, SF_GET_PARA_VALUE(2, 'SORT_BUF_SIZE') AS MEM_VALUE\nUNION ALL SELECT 'HJ_BUF_SIZE', SF_GET_PARA_VALUE(1, 'HJ_BUF_SIZE'), SF_GET_PARA_VALUE(2, 'HJ_BUF_SIZE')\nUNION ALL SELECT 'HAGR_BUF_SIZE', SF_GET_PARA_VALUE(1, 'HAGR_BUF_SIZE'), SF_GET_PARA_VALUE(2, 'HAGR_BUF_SIZE')\nUNION ALL SELECT 'TEMP_SIZE', SF_GET_PARA_VALUE(1, 'TEMP_SIZE'), SF_GET_PARA_VALUE(2, 'TEMP_SIZE');",
            how_to_read='INI_VALUE 是 dm.ini 文件值，MEM_VALUE 是内存生效值；两者不一致说明改过未生效。SORT/HAGR/HASH 类步骤行数大时重点看。'),
        'sysstats': dict(title='统计信息原始记录（SYSSTATS）',
            purpose='确认 {real_table} 到底有没有收集过统计信息，优化器记录的总行数是多少。',
            sql="SELECT * FROM SYSSTATS\nWHERE ID = (SELECT ID FROM SYSOBJECTS WHERE NAME = '{table}' AND TYPE$ = 'SCHOBJ');",
            how_to_read='无返回行 = 从未收集过统计信息；T_TOTAL 与实际行数差距大 = 统计信息过期。'),
    },
    'mysql': {
        'table_stats': dict(title='优化器掌握的表行数与统计信息',
            purpose='看 {real_table} 的估算行数、数据/索引体积与统计信息更新时间。',
            sql="SELECT TABLE_NAME, TABLE_ROWS, DATA_LENGTH, INDEX_LENGTH, UPDATE_TIME\nFROM information_schema.TABLES\nWHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = '{table}';",
            how_to_read='TABLE_ROWS 是估算值，与真实量级差很多时先 ANALYZE TABLE；DATA_LENGTH 大时全表扫描代价高。'),
        'index_columns': dict(title='条件列/排序列上有没有索引',
            purpose='核对 {real_table} 的这些列（{cols_text}）是否已有索引及其位置。',
            sql="SELECT INDEX_NAME, COLUMN_NAME, SEQ_IN_INDEX, CARDINALITY, NON_UNIQUE\nFROM information_schema.STATISTICS\nWHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = '{table}' AND COLUMN_NAME IN ({cols})\nORDER BY INDEX_NAME, SEQ_IN_INDEX;",
            how_to_read='无返回行 = 这些列没有索引；有则返回看 SEQ_IN_INDEX 顺序与 CARDINALITY（选择性）。'),
        'index_order': dict(title='整张表的索引列顺序',
            purpose='看 {real_table} 现有复合索引的列顺序，判断能否消除排序或做成覆盖索引。',
            sql="SELECT INDEX_NAME, COLUMN_NAME, SEQ_IN_INDEX, CARDINALITY\nFROM information_schema.STATISTICS\nWHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = '{table}'\nORDER BY INDEX_NAME, SEQ_IN_INDEX;",
            how_to_read='复合索引按 SEQ_IN_INDEX 看顺序；顺序不匹配 ORDER BY 就会出现 Using filesort。'),
        'column_types': dict(title='相关列的数据类型',
            purpose='核对 {real_table} 上这些列（{cols_text}）的类型，排查隐式转换。',
            sql="SELECT COLUMN_NAME, DATA_TYPE, COLUMN_TYPE, IS_NULLABLE, COLUMN_KEY\nFROM information_schema.COLUMNS\nWHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = '{table}' AND COLUMN_NAME IN ({cols})\nORDER BY ORDINAL_POSITION;",
            how_to_read='字符列与数字比较、不同字符集/排序规则的连接列，都会导致索引失效。'),
        'matched_rows': dict(title='原始 WHERE 条件真实命中多少行',
            purpose='按原 SQL 的 WHERE 条件实查 {real_table}，与计划里的 rows 对比。',
            sql="SELECT COUNT(*) AS MATCHED_ROWS\nFROM {real_table}\nWHERE {where};",
            how_to_read='命中行数很少却 type=ALL 全表扫描，就值得补索引；与 rows 差距大说明统计信息不准。',
            caution='只读查询，但会按条件扫表；大表请在业务低峰执行。'),
        'total_rows': dict(title='表的真实总行数',
            purpose='拿 {real_table} 的真实总行数与 TABLE_ROWS、计划预估行数对照。',
            sql="SELECT COUNT(*) AS TOTAL_ROWS FROM {real_table};",
            how_to_read='与 TABLE_ROWS 差距大 = 统计信息过期。',
            caution='全表 COUNT 有代价，大表请在业务低峰执行。'),
        'column_distribution': dict(title='条件列的数据分布与倾斜',
            purpose='看 {real_table}.{col} 的值分布，判断索引选择性与数据倾斜。',
            sql="SELECT {col} AS COL_VALUE, COUNT(*) AS CNT\nFROM {real_table}\nGROUP BY {col}\nORDER BY CNT DESC\nLIMIT 20;",
            how_to_read='某个值占比极高时，即便有索引优化器也可能选全扫。',
            caution='大表分组有代价，低峰执行。'),
        'param_memory': dict(title='排序/临时表/连接缓冲参数',
            purpose='确认与这一步异常相关的排序与临时表缓冲区是否偏小。',
            sql="SHOW VARIABLES WHERE Variable_name IN ('sort_buffer_size', 'tmp_table_size', 'max_heap_table_size', 'join_buffer_size', 'innodb_buffer_pool_size');",
            how_to_read='Using filesort / Using temporary 且行数大时，这些值偏小会放大磁盘排序与临时表开销。'),
    },
    'oracle': {
        'table_stats': dict(title='优化器掌握的表行数与统计信息',
            purpose='看 {real_table} 的估算行数、块数与统计信息收集时间。',
            sql="SELECT OWNER, TABLE_NAME, NUM_ROWS, BLOCKS, LAST_ANALYZED\nFROM DBA_TABLES\nWHERE TABLE_NAME = UPPER('{table}');",
            how_to_read='NUM_ROWS 与实际差很多、LAST_ANALYZED 过旧，先收集统计信息。'),
        'index_columns': dict(title='条件列/排序列上有没有索引',
            purpose='核对 {real_table} 的这些列（{cols_text}）是否已有可用索引及位置。',
            sql="SELECT INDEX_NAME, COLUMN_NAME, COLUMN_POSITION, DESCEND\nFROM DBA_IND_COLUMNS\nWHERE TABLE_NAME = UPPER('{table}') AND COLUMN_NAME IN ({cols})\nORDER BY INDEX_NAME, COLUMN_POSITION;",
            how_to_read='无返回行 = 这些列完全没有索引；有返回行看 COLUMN_POSITION 顺序是否匹配 WHERE / ORDER BY。'),
        'index_order': dict(title='整张表的索引列顺序',
            purpose='看 {real_table} 现有复合索引的列顺序。',
            sql="SELECT INDEX_NAME, COLUMN_NAME, COLUMN_POSITION, DESCEND\nFROM DBA_IND_COLUMNS\nWHERE TABLE_NAME = UPPER('{table}')\nORDER BY INDEX_NAME, COLUMN_POSITION;",
            how_to_read='顺序不匹配 ORDER BY 会出现 SORT ORDER BY；不含 SELECT 列就会回表。'),
        'column_types': dict(title='相关列的数据类型与直方图',
            purpose='核对 {real_table} 上这些列（{cols_text}）的类型、唯一值与直方图。',
            sql="SELECT COLUMN_NAME, DATA_TYPE, DATA_LENGTH, NULLABLE, NUM_DISTINCT, HISTOGRAM\nFROM DBA_TAB_COLUMNS\nWHERE TABLE_NAME = UPPER('{table}') AND COLUMN_NAME IN ({cols})\nORDER BY COLUMN_ID;",
            how_to_read='NUM_DISTINCT 低说明选择性差；HISTOGRAM 缺失且数据倾斜时优化器容易估错行数。'),
        'matched_rows': dict(title='原始 WHERE 条件真实命中多少行',
            purpose='按原 SQL 的 WHERE 条件实查 {real_table}，与计划里的 cardinality 对比。',
            sql="SELECT COUNT(*) AS MATCHED_ROWS\nFROM {real_table}\nWHERE {where};",
            how_to_read='命中行数很少却 TABLE ACCESS FULL，就值得补索引；与 CARDINALITY 差距大说明统计信息不准。',
            caution='只读查询，但会按条件扫表；大表请在业务低峰执行。'),
        'total_rows': dict(title='表的真实总行数',
            purpose='拿 {real_table} 的真实总行数与 NUM_ROWS 对照。',
            sql="SELECT COUNT(*) AS TOTAL_ROWS FROM {real_table};",
            how_to_read='与 NUM_ROWS 差距大 = 统计信息过期。',
            caution='全表 COUNT 有代价，大表请在业务低峰执行。'),
        'column_distribution': dict(title='条件列的数据分布与倾斜',
            purpose='看 {real_table}.{col} 的值分布，判断索引选择性。',
            sql="SELECT {col} AS COL_VALUE, COUNT(*) AS CNT\nFROM {real_table}\nGROUP BY {col}\nORDER BY CNT DESC\nFETCH FIRST 20 ROWS ONLY;",
            how_to_read='某个值占比极高时，即便有索引优化器也可能选全扫。',
            caution='大表分组有代价，低峰执行。'),
        'param_memory': dict(title='内存与工作区参数',
            purpose='确认与这一步异常相关的 PGA / 工作区是否够用。',
            sql="SELECT NAME, VALUE FROM V$PARAMETER\nWHERE NAME IN ('pga_aggregate_target', 'pga_aggregate_limit', 'workarea_size_policy', 'sort_area_size', 'hash_area_size');",
            how_to_read='workarea_size_policy=AUTO 时看 PGA 总量；排序/哈希频繁落临时表空间说明工作区不足。'),
    },
    'postgresql': {
        'table_stats': dict(title='优化器掌握的表行数与统计信息',
            purpose='看 {real_table} 的活行数、死行数与上次 ANALYZE 时间。',
            sql="SELECT relname, n_live_tup, n_dead_tup, last_analyze, last_autoanalyze\nFROM pg_stat_user_tables\nWHERE relname = '{table}';",
            how_to_read='n_dead_tup 占比高或 last_analyze 过旧，先 ANALYZE；n_live_tup 与计划 rows 差距大说明统计信息不准。'),
        'index_columns': dict(title='条件列/排序列上有没有索引',
            purpose='核对 {real_table} 的这些列（{cols_text}）是否已被索引覆盖。',
            sql="SELECT indexname, indexdef FROM pg_indexes\nWHERE tablename = '{table}';",
            how_to_read='在 indexdef 里找 {cols_text} 这些列：没出现 = 缺索引；出现但顺序与 ORDER BY 不符 = 会额外 Sort。'),
        'index_order': dict(title='整张表的索引定义',
            purpose='看 {real_table} 现有索引的列顺序，判断能否消除排序。',
            sql="SELECT indexname, indexdef FROM pg_indexes WHERE tablename = '{table}';",
            how_to_read='复合索引按 indexdef 里的列顺序看；顺序不匹配 ORDER BY 会出现 Sort 节点。'),
        'column_types': dict(title='相关列的统计与数据分布',
            purpose='看 {real_table} 上这些列（{cols_text}）的 n_distinct、空值比例与高频值。',
            sql="SELECT attname, n_distinct, null_frac, most_common_vals\nFROM pg_stats\nWHERE tablename = '{table}' AND attname IN ({cols});",
            how_to_read='n_distinct 接近 -1 表示唯一值多、选择性好；most_common_vals 里某值占比极高说明倾斜。'),
        'matched_rows': dict(title='原始 WHERE 条件真实命中多少行',
            purpose='按原 SQL 的 WHERE 条件实查 {real_table}，与计划里的 rows 对比。',
            sql="SELECT COUNT(*) AS MATCHED_ROWS\nFROM {real_table}\nWHERE {where};",
            how_to_read='命中行数很少却 Seq Scan，就值得补索引；与 rows 差距大说明统计信息不准。',
            caution='只读查询，但会按条件扫表；大表请在业务低峰执行。'),
        'total_rows': dict(title='表的真实总行数',
            purpose='拿 {real_table} 的真实总行数与 n_live_tup 对照。',
            sql="SELECT COUNT(*) AS TOTAL_ROWS FROM {real_table};",
            how_to_read='与 n_live_tup 差距大 = 统计信息过期。',
            caution='全表 COUNT 有代价，大表请在业务低峰执行。'),
        'column_distribution': dict(title='条件列的数据分布与倾斜',
            purpose='看 {real_table}.{col} 的值分布，判断索引选择性。',
            sql="SELECT {col} AS COL_VALUE, COUNT(*) AS CNT\nFROM {real_table}\nGROUP BY {col}\nORDER BY CNT DESC\nLIMIT 20;",
            how_to_read='某个值占比极高时，即便有索引优化器也可能选全扫。',
            caution='大表分组有代价，低峰执行。'),
        'param_memory': dict(title='内存与代价参数',
            purpose='确认与这一步异常相关的 work_mem 等参数是否偏小。',
            sql="SELECT name, setting, unit FROM pg_settings\nWHERE name IN ('work_mem', 'shared_buffers', 'effective_cache_size', 'random_page_cost');",
            how_to_read='work_mem 偏小时 Sort / Hash 会落盘（EXPLAIN ANALYZE 里能看到 Disk 用量）。'),
    },
}
# OceanBase 两种模式沿用 MySQL / Oracle 兼容视图
EVIDENCE_TEMPLATES['oceanbase_mysql'] = EVIDENCE_TEMPLATES['mysql']
EVIDENCE_TEMPLATES['oceanbase_oracle'] = EVIDENCE_TEMPLATES['oracle']

# 异常点 → 需要哪些取证动作。顺序即页面上的展示顺序，同一条 SQL 命中多个异常点时合并说明。
ISSUE_EVIDENCE: dict[str, list[str]] = {
    'full_table_scan': ['index_columns', 'matched_rows', 'table_stats', 'column_types', 'index_order'],
    'missing_index': ['index_columns', 'matched_rows', 'column_types', 'index_order'],
    'poor_selectivity': ['column_distribution', 'matched_rows', 'index_columns', 'table_stats'],
    'filesort': ['index_order', 'matched_rows', 'param_memory', 'column_types'],
    'sort_cost': ['index_order', 'matched_rows', 'param_memory', 'column_types'],
    'estimate_deviation': ['table_stats', 'sysstats', 'matched_rows'],
    'large_rows': ['matched_rows', 'table_stats', 'index_columns'],
    'implicit_cast': ['column_types', 'index_columns'],
    'predicate_not_pushed': ['index_columns', 'sysstats', 'table_stats'],
    'bookmark_lookup': ['index_order', 'column_types'],
    'hash_aggregate': ['param_memory', 'matched_rows', 'table_stats'],
    'hash_join_memory': ['param_memory', 'matched_rows', 'table_stats'],
    'temporary_table': ['param_memory', 'matched_rows'],
    'index_full_scan': ['index_order', 'column_types', 'matched_rows'],
}
# 正常/未命中异常的步骤，只给两条带真实表名的基础体检，不再塞通用清单
BASE_EVIDENCE = ['table_stats', 'index_columns']

EVIDENCE_GROUP = {
    'dameng': 'dameng', 'mysql': 'mysql', 'oceanbase_mysql': 'mysql',
    'oracle': 'oracle', 'oceanbase_oracle': 'oracle', 'postgresql': 'postgresql',
}


def _dict_name(dialect: str, name: str) -> str:
    """达梦/Oracle 兼容字典里对象名按大写存储，其余方言保持原始大小写。"""
    return name.upper() if dialect in ('dameng', 'oracle', 'oceanbase_oracle') else name


def _fill_template(text: str, *, table: str, real_table: str, cols: list[str], col: str,
                   where: str) -> str | None:
    """把模板占位符换成真实对象名；任何必需信息缺失就返回 None（整条不生成）。"""
    needs = {
        '{table}': table, '{real_table}': real_table,
        '{cols}': in_list(cols) if cols else '', '{cols_text}': ', '.join(cols),
        '{col}': col, '{where}': where,
    }
    for key, value in needs.items():
        if key in text and not value:
            return None
    for key, value in needs.items():
        text = text.replace(key, value)
    return text


def _evidence_for_node(plan: PlanResult, issues: list[Issue], facts: SqlFacts,
                       node: PlanNode) -> list[dict]:
    """针对单个步骤的异常点，生成一组「已填好真实对象名」的取证查询。"""
    dialect = plan.dialect
    templates = EVIDENCE_TEMPLATES.get(EVIDENCE_GROUP.get(dialect, 'mysql'), {})
    real_table = facts.table_for(node.table, dialect)
    table = _dict_name(dialect, real_table)
    cols = facts.columns_for(dialect, 'where_columns', 'order_columns',
                             'group_columns', 'join_columns', 'select_columns')
    where_col = facts.columns_for(dialect, 'where_columns')
    col = where_col[0] if where_col else ''
    where = facts.where_clause.strip().rstrip(';')
    if has_bind_vars(where):
        where = ''   # 带绑定变量的 WHERE 不能原样复用
    node_issues = [i for i in issues if i.node_id == node.id]
    step_title = _step_title(plan, node)
    keys: list[str] = []
    for issue in node_issues:
        for key in ISSUE_EVIDENCE.get(issue.issue_type, []):
            if key not in keys:
                keys.append(key)
    if not keys:
        keys = list(BASE_EVIDENCE)
    # 异常点说明：让每条 SQL 都能说清「针对哪个疑点」，而不是一份通用体检清单
    point = '、'.join(f'「{i.title}」' for i in node_issues) or '这一步的基础体检'
    picked: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for key in keys:
        item = templates.get(key)
        if not item:
            continue
        sql = _fill_template(item['sql'], table=table, real_table=real_table,
                             cols=cols, col=col, where=where)
        if not sql:
            continue
        uid = (item['title'], sql)
        if uid in seen:
            continue
        seen.add(uid)
        picked.append(dict(
            title=item['title'],
            purpose=_fill_template(item['purpose'], table=table, real_table=real_table,
                                   cols=cols, col=col, where=where) or item['purpose'],
            sql=sql,
            how_to_read=_fill_template(item['how_to_read'], table=table, real_table=real_table,
                                       cols=cols, col=col, where=where) or item['how_to_read'],
            caution=item.get('caution', ''),
            target=f'{step_title} 的 {point}',
            related_issues=[i.issue_type for i in node_issues if key in ISSUE_EVIDENCE.get(i.issue_type, [])],
            node_id=node.id, step_title=step_title,
        ))
    return picked


def _to_queries(items: list[dict]) -> list[DiagnosticQuery]:
    return [DiagnosticQuery(
        id=f'Q{i}', title=x['title'], purpose=x['purpose'], sql=x['sql'],
        how_to_read=x['how_to_read'], related_issues=x['related_issues'],
        category='query', caution=x.get('caution', ''),
        node_id=x.get('node_id', ''), step_title=x.get('step_title', ''),
        phase='diagnose', target=x.get('target', ''),
    ) for i, x in enumerate(items, 1)]


def build_targeted_queries(plan: PlanResult, issues: list[Issue], sql: str,
                           node: PlanNode | None = None) -> list[DiagnosticQuery]:
    """依据原始 SQL + 执行计划异常点生成取证 SQL（全部已填好真实表名/列名/WHERE）。

    node 为 None 时聚合所有步骤（用于分析报告与内置大模型上下文）；
    指定 node 时只生成该步骤的，用于点击步骤后页面展示。
    """
    facts = parse_sql(sql)
    if not facts.tables and not any(n.table for n in walk(plan.root)):
        return []   # 原始 SQL 和计划都没给出表，宁可不生成，也不造通用模板
    nodes = [node] if node else list(walk(plan.root))
    items: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for item_node in nodes:
        for item in _evidence_for_node(plan, issues, facts, item_node):
            uid = (item['title'], item['sql'])
            if uid in seen:
                continue
            seen.add(uid)
            items.append(item)
    return _to_queries(items)


def _main_table(plan: PlanResult) -> str:
    """挑一张最有代表性的表：异常步骤里的表优先，其次要留意的，最后是计划识别到的表。"""
    nodes = list(walk(plan.root))
    for target in ('abnormal', 'attention'):
        for node in nodes:
            if node.status == target and node.table: return node.table
    for node in nodes:
        if node.table: return node.table
    return (plan.tables or ['your_table'])[0]


def _clean_table(name: str) -> str:
    """去掉可能带上的模式前缀与引号，只留表名，避免拼进 SQL 出现语法问题。"""
    return str(name or 'your_table').split('.')[-1].strip('"[]`') or 'your_table'


def build_diagnostic_queries(plan: PlanResult, issues: list[Issue], sql: str = '') -> list[DiagnosticQuery]:
    """全量取证清单：同样按「原始 SQL + 各步骤异常点」生成，不再是通用查询库里挑模板。

    用于本地规则报告与内置大模型上下文；前端点击步骤走 build_step_queries，两者同源。
    """
    return build_targeted_queries(plan, issues, sql)


def _step_lines(plan: PlanResult) -> list[str]:
    """把每一步的结论摊成表格行，供 AI 直接对照，不用再猜哪步异常。"""
    labels = {'normal': '正常', 'attention': '要留意', 'abnormal': '异常'}
    lines = ['| 步 | 算子 | 结论 | 在干嘛 | 为什么异常 | DBA 怎么做（先不动 SQL） | 预估行数 | 成本 |',
             '| --- | --- | --- | --- | --- | --- | --- | --- |']
    for index, node in enumerate(walk(plan.root), 1):
        cells = [str(index), node.operation, labels.get(node.status or 'normal', '正常'),
                 node.plain_explanation or node.explanation or '', node.plain_reason or '',
                 node.plain_fix or '', f'{node.rows:,}' if node.rows is not None else '',
                 f'{node.cost:,.0f}' if node.cost is not None else '']
        lines.append('| ' + ' | '.join(c.replace('|', '/').replace('\n', ' ') for c in cells) + ' |')
    return lines


def build_ai_context(plan: PlanResult, issues: list[Issue], sql: str,
                      queries: list[DiagnosticQuery], plan_text: str = '') -> str:
    """生成一份可直接复制给「旁边的 AI」的完整上下文包。

    包含：原始 SQL、执行计划原文、每步结论、问题清单、排查 SQL 及其判据、
    粘贴查询结果的占位区，以及给 AI 的任务口径（严格依据上下文、优先不动 SQL）。
    """
    nodes = list(walk(plan.root))
    abnormal = [n for n in nodes if n.status == 'abnormal']
    attention = [n for n in nodes if n.status == 'attention']
    verdict = '这份计划有明显问题，建议处理' if abnormal else ('这份计划大体正常，有几处要留意' if attention else '这份计划没发现明显问题')
    lines = [
        '# 执行计划体检上下文包（请连同查询结果一起发给 AI）', '',
        '> 用法：先跑下面第 4 节的排查 SQL，把结果按编号粘到第 5 节，再把这整段发给 AI。',
        '> 本段已包含完整背景，AI 不需要再猜环境、也不需要重新解读计划。', '',
        '## 1. 基本信息', '',
        f'- 数据库方言：{DIALECT_NAMES.get(plan.dialect, plan.dialect)}',
        f'- 计划步骤数：{plan.node_count}；识别到表：{", ".join(plan.tables) or "（计划中未标注表名）"}',
        f'- 本地规则体检结论：**{verdict}**；异常 {len(abnormal)} 步、要留意 {len(attention)} 步、正常 {len(nodes) - len(abnormal) - len(attention)} 步',
    ]
    if abnormal:
        first = abnormal[0]
        lines.append(f'- 最该先看：`{first.operation}` —— {first.plain_reason or ""} {first.plain_fix or ""}')
    lines += ['', '### 原始 SQL', '', '```sql', sql.strip() or '（未提供原始 SQL）', '```', '',
              '### 执行计划原文', '', '```text', (plan_text.strip() or '（未提供计划原文，请参考第 2 节步骤表）'), '```', '',
              '## 2. 每一步的判定（正常 / 要留意 / 异常）', ''] + _step_lines(plan) + ['',
              '### 每一步对应原始 SQL 的哪几段（与界面高亮的是同一份）', '']
    facts_for_links = parse_sql(sql)
    for index, node in enumerate(nodes, 1):
        links = link_for_node(node, facts_for_links, sql)
        if links:
            lines.append(f'- 第 {index} 步 `{node.operation}`：' + '、'.join(f'「{l.part}」' for l in links))
    lines += ['', '## 3. 规则诊断问题清单', '']
    if not issues:
        lines.append('未发现明显的规则风险，仍需结合真实数据量与业务耗时判断。')
    for index, issue in enumerate(issues, 1):
        lines += [f"{index}. **{issue.title}**（{issue.severity} / {issue.issue_type}）：{issue.description}"]
        lines += [f'   - {s}' for s in issue.suggestions]
    lines += ['', '## 4. 针对异常点的排查 SQL（编号对应第 5 节）', '',
              '> 以下 SQL 已依据原始 SQL 里的真实表名、条件列与 WHERE 条件生成，可直接执行，无需替换占位符。', '',
              f'> 从原始 SQL 识别到：{parse_sql(sql).summary()}', '']
    for q in queries:
        tag = '【只读排查】' if q.category == 'query' else '【需 DBA 确认后执行】'
        lines += [f'### {q.id}. {tag}{q.title}', '', f'- 为什么查：{q.purpose}']
        if q.related_issues:
            lines.append(f'- 对应问题类型：{", ".join(q.related_issues)}')
        lines += ['', '```sql', q.sql, '```', '', f'- 结果怎么看：{q.how_to_read}']
        if q.caution: lines.append(f'- 注意：{q.caution}')
        lines.append('')
    lines += ['## 5. 排查结果（请逐条粘贴上面 SQL 的查询结果）', '']
    for q in queries:
        lines += [f'### {q.id} {q.title} 的结果', '```text', '（把查询结果贴在这里；没跑就写「未执行」）', '```', '']
    lines += ['## 6. 给 AI 的任务说明', '',
              '你是资深 DBA，请严格依据上面第 1～5 节的上下文与查询结果分析，不要脱离计划另造一套结论。要求：',
              '1. 先给一句话结论：这份计划到底哪里慢、要不要紧，依据是哪几步和哪几条查询结果；',
              '2. 逐条核对第 2 节的判定是否成立；若查询结果不支持，明确说明「证据不足，需要补充 XX」，不要硬下结论；',
              '3. 优化建议按 DBA 口径排序，优先给**不需要改 SQL** 的手段：补索引/覆盖索引 → 更新统计信息与直方图 → 调整排序、哈希内存参数 → 核对表结构与列类型；SQL 改写只在最后作为「实在不行再考虑」单列一条；',
              '4. 每条动作写成能照着做的具体语句（可替换占位符），并说明怎么对比验证前后快慢；',
              '5. 不要编造实际耗时、行数、参数值或查询结果里没有的信息；查询结果标「未执行」的，就说明这步还不能下结论。',
              '6. 最后给出「改完怎么验证」：执行 DBA 动作后重跑 EXPLAIN，把新计划贴回工具重新分析，对比异常步数是否减少，形成闭环。', '']
    return '\n'.join(lines)


# ---------------------------------------------------------------------------
# 闭环的「验证」环节：改完 DBA 动作后，在库里重跑 EXPLAIN 拿新计划，
# 再把新计划贴回工具重新分析，对比异常步数是否减少。
# ---------------------------------------------------------------------------
VERIFY_QUERIES = {
    'dameng': dict(title='重跑执行计划，验证优化是否生效', phase='verify',
        purpose='改完索引/统计信息/参数后重新看计划，确认这一步是否不再全扫、排序是否消失。',
        sql="EXPLAIN FOR <原始SQL>;",
        how_to_read='原始 SQL 已自动带入（达梦也支持 EXPLAIN <原始SQL>）。把输出整段复制，贴回工具重新解析，对比异常步数。'),
    'mysql': dict(title='重跑执行计划，验证优化是否生效', phase='verify',
        purpose='改完索引/统计信息后重新看计划，确认 type、key、rows 是否改善。',
        sql="EXPLAIN <原始SQL>;\n-- 需要真实耗时可加（会执行 SQL，谨慎）：EXPLAIN ANALYZE <原始SQL>;",
        how_to_read='重点看 type 是否从 ALL 变 range/ref、key 是否用上索引、rows 是否下降；把输出贴回工具重新解析。'),
    'oracle': dict(title='重跑执行计划，验证优化是否生效', phase='verify',
        purpose='改完索引/统计信息后重新看计划。',
        sql="EXPLAIN PLAN FOR <原始SQL>;\nSELECT * FROM TABLE(DBMS_XPLAN.DISPLAY);",
        how_to_read='对比 OPERATION、ROWS、COST 是否改善，再把输出贴回工具重新解析。'),
    'postgresql': dict(title='重跑执行计划，验证优化是否生效', phase='verify',
        purpose='改完索引/ANALYZE 后重新看计划。',
        sql="EXPLAIN <原始SQL>;\n-- 需要真实行数与耗时可加（会执行 SQL，谨慎）：EXPLAIN (ANALYZE, BUFFERS) <原始SQL>;",
        how_to_read='对比是否还走 Seq Scan、rows 估算是否贴近实际；把输出贴回工具重新解析。'),
}
VERIFY_QUERIES['oceanbase_mysql'] = VERIFY_QUERIES['mysql']
VERIFY_QUERIES['oceanbase_oracle'] = VERIFY_QUERIES['oracle']

STATUS_LABELS = {'normal': '正常', 'attention': '要留意', 'abnormal': '异常'}

# 发给「旁边的 AI」的任务口径：核心是让它结合原始 SQL 与执行计划、依据真实查询结果回复调优方向。
# 前端把用户查回来的结果填入第 4 节后，用的也是这一段，保证两边说法完全一致。
STEP_AI_TASK = '''你是资深 DBA，请结合下面第 1 节的原始 SQL、第 2 节的执行计划原文、第 3 节这一步的异常点判定，以及第 4 节我在数据库里实际查到的结果，给出这一步的**调优方向**。
第 4 节的查询是针对该异常点、依据我的原始 SQL 里的真实表名/条件列/WHERE 条件生成的取证结果，请据此判断，不要另起一套通用建议。
要求：
1. 先给一句话结论：这一步是不是真的慢、瓶颈在哪，依据是哪几步计划和哪几条查询结果；证据不足就明说还需要补查什么，不要硬下结论。
2. 调优方向按 DBA 口径排序，优先给**不需要改 SQL** 的数据库侧动作：补索引/覆盖索引 → 更新统计信息与直方图 → 调整排序、哈希内存参数 → 核对表结构与列类型；SQL 改写只在最后单列一条并标注「实在不行再考虑」。
3. 每条动作写成能照着做的具体语句（对象名直接用第 1 节与第 4 节里出现的真实表名和列名），并说明预期让计划里的哪一步发生变化。
4. 给出改完后的验证方法：重跑 EXPLAIN，把新计划贴回工具重新分析，对比异常步数是否减少。
5. 不要编造耗时、行数、参数值或查询结果里没有的信息；结果标「未执行」的，就说明这步还不能下结论。'''


def _step_title(plan: PlanResult, node: PlanNode) -> str:
    """给步骤一个人类可读的编号标题，上下文包与界面共用。"""
    for index, item in enumerate(walk(plan.root), 1):
        if item.id == node.id: return f'第 {index} 步 {node.operation}'
    return node.operation


def build_step_queries(plan: PlanResult, issues: list[Issue], sql: str, node: PlanNode) -> list[DiagnosticQuery]:
    """点击某一步后展示的清单：依据原始 SQL 与该步异常点生成的取证 SQL + 一条改完验证。

    所有取证 SQL 都已填好真实表名、列名和 WHERE 条件，用户拿去库里就能跑，
    不需要替换任何占位符；验证 SQL 也自动带上原始语句。
    """
    queries = build_targeted_queries(plan, issues, sql, node)
    verify = VERIFY_QUERIES.get(plan.dialect, VERIFY_QUERIES['mysql'])
    text = verify['sql']
    if sql.strip():
        text = text.replace('<原始SQL>', sql.strip().rstrip(';'))
    if '<原始SQL>' in text:
        text = text.replace('<原始SQL>', '/* 未识别到原始 SQL，请手动填入 */')  # 兜底：不留下尖括号占位
    queries.append(DiagnosticQuery(
        id=f'Q{len(queries) + 1}', title=verify['title'], purpose=verify['purpose'],
        sql=text, how_to_read=verify['how_to_read'], related_issues=[],
        category='query', caution='', node_id=node.id, step_title=_step_title(plan, node),
        phase='verify', target='改完 DBA 动作后重跑，确认这一步的异常是否消失',
    ))
    return queries


def _step_summary(node: PlanNode) -> str:
    """把这一步的说明摊成人话文本，作为发给 AI 的背景（不塞表格、不堆术语）。"""
    lines = [f'结论：{STATUS_LABELS.get(node.status or "normal", "正常")}',
             f'这步在干嘛：{node.plain_explanation or node.explanation or ""}']
    if node.plain_reason: lines.append(f'为什么异常：{node.plain_reason}')
    if node.plain_fix: lines.append(f'DBA 侧动作（先不动 SQL）：{node.plain_fix}')
    if node.table: lines.append(f'涉及表：{node.table}')
    if node.rows is not None: lines.append(f'预估行数：{node.rows:,}')
    if node.cost is not None: lines.append(f'优化器成本：{node.cost:,.0f}')
    return '\n'.join(lines)


def build_step_ai_message(plan: PlanResult, issues: list[Issue], sql: str,
                          queries: list[DiagnosticQuery], plan_text: str,
                          node: PlanNode, results: dict[str, str] | None = None) -> str:
    """拼装发给「旁边 AI」的完整消息：任务口径 + 原始 SQL + 执行计划 + 这一步判定 + 查询 SQL 与实际结果。

    results 形如 {查询编号: 用户在数据库里查回来的结果}；没跑的写「未执行」。
    前端把用户贴回来的结果按同样的结构拼装，后端这里生成默认模板，两边口径一致。
    """
    results = results or {}
    title = _step_title(plan, node)
    node_issues = [i for i in issues if i.node_id == node.id]
    lines = [
        f'# 请分析执行计划的「{title}」，给出调优方向', '',
        '> 下面已给齐原始 SQL、执行计划原文、这一步的判定和我实际查到的结果，请直接据此分析，不要再索要环境信息。', '',
        '## 0. 任务说明', '', STEP_AI_TASK, '',
        '## 1. 原始 SQL', '', '```sql', sql.strip() or '（未提供原始 SQL）', '```', '',
        f'> 从原始 SQL 识别到：{parse_sql(sql).summary()}', '',
        '## 2. 执行计划原文', '', f'> 数据库方言：{DIALECT_NAMES.get(plan.dialect, plan.dialect)}', '',
        '```text', plan_text.strip() or '（未提供计划原文）', '```', '',
        f'## 3. 这一步的判定（{STATUS_LABELS.get(node.status or "normal", "正常")}）', '',
        _step_summary(node), '',
    ]
    # 把「这一步在干原始 SQL 的哪一段」也交给 AI，和界面上高亮指向的是同一份说明
    link_text = format_sql_links(link_for_node(node, parse_sql(sql), sql))
    if link_text:
        lines += [link_text, '']
    if node_issues:
        lines += ['这一步命中的异常点：', '']
        for index, issue in enumerate(node_issues, 1):
            lines.append(f"{index}. **{issue.title}**（{issue.issue_type}）：{issue.description}")
            lines += [f'   - {s}' for s in issue.suggestions]
        lines.append('')
    lines += ['## 4. 针对异常点跑的排查 SQL 与结果', '',
              '> 以下 SQL 已按原始 SQL 的真实表名、条件列与 WHERE 条件生成，可直接执行，无需替换占位符。', '']
    for q in queries:
        if q.phase == 'verify': continue  # 验证 SQL 单列在最后一节，不混进取证结果区
        tag = '【需 DBA 确认后执行】' if q.category == 'action' else '【只读排查】'
        lines += [f'### {q.id}. {tag}{q.title}', '', f'- 为什么查：{q.purpose}', '',
                  '```sql', q.sql, '```', '', f'- 结果怎么看：{q.how_to_read}']
        if q.caution: lines.append(f'- 注意：{q.caution}')
        got = (results.get(q.id) or '').strip()
        lines += ['', '实际查询结果：', '```text', got or '未执行', '```', '']
    verify = [q for q in queries if q.phase == 'verify']
    if verify:
        lines += ['## 5. 改完后的验证步骤', '']
        for q in verify:
            lines += [f'### {q.id}. {q.title}', '', '```sql', q.sql, '```', '', f'- {q.how_to_read}', '']
    lines += ['## 6. 请开始回复调优方向', '', '（请严格按第 0 节的要求回答。）', '']
    return '\n'.join(lines)


def build_step_context(plan: PlanResult, issues: list[Issue], sql: str,
                       queries: list[DiagnosticQuery], plan_text: str, node: PlanNode) -> str:
    """兼容旧调用：生成结果未填时的完整上下文模板。"""
    return build_step_ai_message(plan, issues, sql, queries, plan_text, node)


def build_step_contexts(plan: PlanResult, issues: list[Issue], sql: str,
                        plan_text: str = '') -> dict[str, StepContext]:
    """一次性为每一步生成上下文，前端点任意步骤即可展示，无需额外请求。

    除清单与模板外，还把「原始 SQL / 计划原文 / 步骤结论 / 任务口径」单独返回，
    供前端把用户实际查回来的结果填进去后一键复制给旁边的 AI。
    """
    result: dict[str, StepContext] = {}
    facts = parse_sql(sql)
    facts_summary = facts.summary()
    for node in walk(plan.root):
        status = node.status or 'normal'
        # 正常步骤不用去库里查东西：后端就不生成排查 SQL，前端也不展示查询清单，
        # 只留「这一步的结论 + 指向原始 SQL 的哪一段」。
        queries = [] if status == 'normal' else build_step_queries(plan, issues, sql, node)
        links = link_for_node(node, facts, sql)
        points = [f'{i.title}：{i.description}' for i in issues if i.node_id == node.id]
        result[node.id] = StepContext(node_id=node.id, operation=node.operation,
            status=status, queries=queries,
            ai_context=build_step_context(plan, issues, sql, queries, plan_text, node),
            step_title=_step_title(plan, node),
            dialect_name=DIALECT_NAMES.get(plan.dialect, plan.dialect),
            original_sql=sql.strip(), plan_text=plan_text.strip(),
            step_summary=_step_summary(node), task_prompt=STEP_AI_TASK,
            sql_facts=facts_summary, abnormal_points=points,
            sql_links=links, sql_link_text=format_sql_links(links))
    return result


def build_context_for_llm(context: str, limit: int = 12000) -> str:
    """注入本项目大模型提示词时做长度保护，避免超长计划把上下文窗口吃满。"""
    return context if len(context) <= limit else context[:limit] + '\n…（上下文过长已截断，完整内容见界面「交给 AI 的上下文」）'
