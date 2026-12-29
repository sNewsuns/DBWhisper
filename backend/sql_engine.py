import json
import re
import uuid
from typing import Iterable
from .schemas import PlanNode, PlanResult, Issue, AnalysisResult, SqlConnection
from .config import get_settings

SEVERITY_RANK = {'info': 0, 'low': 1, 'medium': 2, 'high': 3, 'critical': 4}
EXPLANATIONS = {
    # 达梦 DM8 执行计划算子：文本计划形如 "#OP: [代价, 行数, 字节]"
    'NSET2': '结果集收集节点，通常位于计划最外层，负责把最终结果返回给客户端，一般不是主要优化点。',
    'PRJT2': '投影运算，计算并输出 SELECT 列与表达式，关注复杂函数或过宽的输出行。',
    'SLCT2': '选择运算，按 WHERE 条件逐行过滤，关注过滤前后行数差距与谓词是否下推。',
    'CSCN2': '聚集索引全扫描，即达梦中的全表扫描，会读取整张表的数据，大表上需重点检查索引。',
    'CSEK2': '聚集索引范围或定位扫描，直接沿聚集索引定位数据，无需二次回表，通常效率较高。',
    'SSEK2': '二级索引范围或定位扫描，先扫描索引定位记录，常与 BLKUP2 回表配合使用。',
    'SSCN': '二级索引全扫描，若查询列被索引覆盖则可能无需回表，否则需关注扫描范围。',
    'BLKUP2': '根据二级索引定位到的 ROWID 回表读取其余列，大量离散回表会产生随机 IO。',
    'HASH2_INNER_JOIN': '哈希内连接，先对一侧构建哈希表再探测匹配，适合大表等值连接，需关注内存与刷盘。',
    'HASH2': '哈希连接，先构建哈希表再探测匹配，适合大表等值连接，但会消耗内存。',
    'NEST_LOOP_INDEX_JOIN2': '嵌套循环索引连接，外表每行驱动一次内表索引查找，适合小驱动集加内表有索引。',
    'NEST_LOOP_JOIN2': '嵌套循环连接，驱动表的行数直接决定循环次数，需确保被驱动侧有高效索引。',
    'MERGE_JOIN': '归并连接，要求两侧输入有序，通常借助索引顺序完成。',
    'AAGR2': '简单聚集，计算无 GROUP BY 的 COUNT、SUM、MAX、MIN 等聚合函数。',
    'FAGR2': '快速聚集，无需读取完整数据即可取得 MIN、MAX、COUNT 等结果。',
    'HAGR2': '基于哈希的分组聚集，分组列无可用顺序时常见，需关注内存与临时空间。',
    'SAGR2': '有序输入上的流式分组聚集，通常借助索引顺序，开销一般低于哈希分组。',
    'SORT3': '排序运算，对应 ORDER BY 或归并前排序，数据量大时可能使用磁盘排序。',
    'SORT2': '排序运算，对应 ORDER BY 或 DISTINCT，数据量大时可能占用排序缓冲区。',
    'TOPN2': '取前 N 条记录，若能借助索引顺序可避免全量排序。',
    'SEMI': '半连接，用于 EXISTS / IN 子查询，只判断另一侧是否存在匹配行。',
    'ANTI': '反连接，用于 NOT EXISTS / NOT IN 子查询，只保留无匹配的行。',
    'TABLE_ACCESS_FULL': '数据库会逐行读取整张表，再检查条件。表越大，成本通常越高。',
    'TABLE_FULL_SCAN': '数据库会扫描整张表。小表可以接受，大表上建议检查索引与过滤条件。',
    'TABLE_SCAN': '扫描表中的数据，需结合扫描行数判断是否成为瓶颈。',
    'TABLE_GET': '通过主键或唯一键直接定位单行，通常是高效访问。',
    'TABLE_RANGE_GET': '通过索引读取一个范围，通常比全表扫描更高效。',
    'INDEX_SCAN': '读取索引结构，需关注扫描范围和回表成本。',
    'NESTED_LOOP_JOIN': '外表的每一行都会驱动一次内表查找；内表有合适索引时效果较好。',
    'HASH_JOIN': '先构建哈希表再匹配，常用于较大的等值连接，但会消耗内存。',
    'SORT': '对结果排序。数据量大时可能使用临时磁盘空间。',
    'AGGREGATE': '执行分组、计数、求和等聚合计算。',
    'FILTER': '根据条件保留或排除数据。过滤越晚，前序步骤处理的数据越多。',
    'LIMIT': '限制最终返回的行数，不一定会减少前面步骤的读取成本。',
    'PROJECTION': '选择需要输出的字段。',
    'PX_COORDINATOR': '协调并行执行 worker 并汇总结果。',
}

# 大白话解释：给不熟悉执行计划的人看，一句话说清「这一步在干什么」，不用专业术语。
# 前端默认只显示这一句，专业解释收进折叠区；匹配时按关键词长度从长到短，避免 SORT 抢先匹配 SORT3。
PLAIN_EXPLANATIONS = {
    'HASH2_INNER_JOIN': '先把一张表做成对照表，再拿另一张表去对号拼接。',
    'NEST_LOOP_INDEX_JOIN2': '拿外面的一行，去里面查一次；外面有多少行就要查多少次。',
    'NEST_LOOP_JOIN2': '拿外面的一行，去里面找一圈；外面有多少行就要找多少圈。',
    'TABLE_ACCESS_FULL': '把整张表从头翻到尾，一行一行看过去。',
    'TABLE_FULL_SCAN': '把整张表从头翻到尾，一行一行看过去。',
    'PX_COORDINATOR': '几路分头干活，最后把结果汇总到一起。',
    'NESTED_LOOP_JOIN': '两张表一行一行对着拼起来。',
    'TABLE_RANGE_GET': '按索引找到一段范围，只翻这一小段。',
    'HASH_JOIN': '先做一张对照表，再拿另一张表去比对拼接。',
    'INDEX_SCAN': '翻索引目录找位置，再决定要不要回表里取数据。',
    'SORT_MERGE_JOIN': '两边先各自排好队，再按顺序对上拼起来。',
    'MATERIALIZED_VIEW': '直接读一张事先存好的结果表。',
    'MERGE_JOIN': '两边先排好队，再按顺序对上拼起来。',
    'AGGREGATE': '做计数、求和、分组这类统计活。',
    'PROJECTION': '只挑出你要看的那几列，别的列不要。',
    'TEMP_TABLE': '中间结果先找个地方临时存一下。',
    'EXCHANGE': '几路分头干活，最后汇总。',
    'DISTRIBUTED': '几台机器分头干活，最后汇总。',
    'SEQ_SCAN': '把整张表从头翻到尾。',
    'TABLE_SCAN': '把表里的数据翻一遍。',
    'TABLE_GET': '按主键直接拿到那一行。',
    'CSCN2': '把整张表从头翻到尾，一行一行看过去。',
    'CSEK2': '按目录直接找到位置，只翻需要的那一小段。',
    'SSEK2': '先查索引目录找到位置，再去表里把数据取出来。',
    'SSCN': '把整本索引目录翻一遍。',
    'BLKUP2': '按索引给的地址，回表里把剩下的列补齐。',
    'HASH2': '先做一张对照表，再拿另一张表去比对拼接。',
    'HAGR2': '分组做统计，数据多时比较费内存。',
    'SAGR2': '顺着已有顺序做分组统计，比较省事。',
    'AAGR2': '做计数、求和这类统计活。',
    'FAGR2': '不用翻完整张表就能算出结果。',
    'SORT3': '把结果按你要求的顺序排好队。',
    'SORT2': '把结果按你要求的顺序排好队。',
    'TOPN2': '只取排在最前面的若干条。',
    'PRJT2': '只挑出你要看的那几列。',
    'SLCT2': '按条件挑出要的行，像从一摞单子里翻出要的那几张。',
    'NSET2': '把最后的结果收拢好，装盘端给你。',
    'SEMI': '只看另一边有没有匹配的行。',
    'ANTI': '只留下另一边没有匹配的行。',
    'SORT': '把结果按你要求的顺序排好队。',
    'SCAN': '把数据翻一遍找符合条件的行。',
    'FILTER': '按条件筛掉不要的行。',
    'LIMIT': '只留最前面的若干行。',
    'JOIN': '把两张表按条件拼在一起。',
    'ALL': '把整张表从头翻到尾。',
}

# 每类问题的「为什么异常 / 怎么改」，全用大白话，供步骤结论直接展示
VERDICT_REASON = {
    'full_table_scan': '把整张表都翻了一遍，表一大就特别费时间。',
    'missing_index': '没用上索引，只能一行一行地找。',
    'filesort': '还要额外排一次队，数据多了会明显变慢。',
    'temporary_table': '中间结果得先找地方临时存一下，多了一道工序。',
    'large_rows': '这一步要处理的数据行太多，后面跟着的步骤都会变重。',
    'poor_selectivity': '翻了很多行，最后留下来的没几行，白读了不少。',
    'estimate_deviation': '数据库估错了行数，可能因此选了不合适的走法。',
    'implicit_cast': '比较的两边类型对不上，索引容易使不上劲。',
    'predicate_not_pushed': '筛选做得太晚，前面白读了很多用不上的行。',
    'bookmark_lookup': '按索引找到地址后，还得一趟趟回表里取剩下的列。',
    'sort_cost': '要排的数据太多了，容易占内存甚至写到磁盘上。',
    'hash_aggregate': '分组统计的数据多，比较吃内存。',
    'hash_join_memory': '拼接两张表时数据量太大，内存吃紧。',
    'index_full_scan': '把整本索引翻了一遍，读得比必要的多。',
}
# 站在 DBA 角度：优先不动 SQL，先走索引、统计信息、参数、表结构这些数据库侧手段
VERDICT_FIX = {
    'full_table_scan': '先别动 SQL：给 WHERE 常用列补个索引，再刷新统计信息让优化器重新选路。',
    'missing_index': '检查条件列索引是否缺失或失效，必要时在线建索引；SQL 保持原样。',
    'filesort': '建一个顺序对得上 ORDER BY 的索引，让数据库省掉这次排队；不用改 SQL。',
    'temporary_table': '看能否让索引覆盖分组列，或调大临时表/排序区参数；SQL 保持原样。',
    'large_rows': '先更新统计信息、确认索引可用，让优化器自己把筛选提前；不用改 SQL。',
    'poor_selectivity': '给最能筛掉数据的列建索引，并更新统计信息；不动 SQL。',
    'estimate_deviation': '收集表和索引统计信息，必要时补直方图，再看一次计划。',
    'implicit_cast': '从表结构层面核对列类型是否一致，或建函数索引；不改 SQL 文本。',
    'predicate_not_pushed': '检查索引与统计信息是否让优化器愿意下推条件；先不动 SQL。',
    'bookmark_lookup': '把要取的列一并放进索引做覆盖索引，少回几趟表；SQL 不用改。',
    'sort_cost': '调大排序缓冲区，或建有序索引消除排序；不改 SQL。',
    'hash_aggregate': '检查分组列索引与哈希/排序区参数；SQL 保持原样。',
    'hash_join_memory': '调整哈希连接相关内存参数并更新统计信息；先不改 SQL。',
    'index_full_scan': '确认索引是否覆盖了查询列，必要时补覆盖索引；不动 SQL。',
}

def reset_diagnosis(plan: PlanResult) -> None:
    """重复诊断前清掉上一轮结果，保证 diagnose 可被多次调用而不重复累加。"""
    for node in walk(plan.root):
        node.severity = 'info'
        node.issues = []
        node.warnings = []
        node.suggestions = []
        node.explanation = None
        node.status = 'normal'
        node.plain_reason = None
        node.plain_fix = None

def _plain_base(op: str) -> str:
    """按算子名给出一句「这步在干嘛」的大白话，不含严重程度结论。"""
    return next((text for key, text in sorted(PLAIN_EXPLANATIONS.items(), key=lambda kv: -len(kv[0])) if key in op),
                '这一步是数据库处理数据的一个环节。')

def fill_plain_explanations(plan: PlanResult) -> PlanResult:
    """仅解析时也给每步下「正常 / 异常」结论并配大白话（纯本地规则，不调用大模型）。"""
    diagnose(plan, '')
    return plan

def _plain_note(node: PlanNode, own_high: bool = False) -> str:
    """给单个步骤生成一句大白话：先说这步在干嘛，再说正常还是异常。"""
    base = _plain_base(node.operation.upper())
    if node.status == 'abnormal':
        return base + '这步有问题，是当前最该先管的地方。'
    if node.status == 'attention':
        return base + ('问题在它下面的步骤里，往下看。' if node.severity in ('critical', 'high') else '这步有点开销，留意一下。')
    return base + '这步正常，不用管。'

def _int(value):
    try: return int(float(str(value).replace(',', '').strip())) if value not in (None, '', 'NULL') else None
    except (ValueError, TypeError): return None

def _float(value):
    try: return float(str(value).replace(',', '').replace('%', '').strip()) if value not in (None, '', 'NULL') else None
    except (ValueError, TypeError): return None

def _operation(value: str) -> str:
    value = re.sub(r'\s+', ' ', value.strip()).upper()
    return value.replace(' ', '_')

class PlanParser:
    def __init__(self, dialect: str):
        self.dialect = dialect
        self.counter = 0

    def node(self, operation: str, **kwargs) -> PlanNode:
        self.counter += 1
        return PlanNode(id=f'n{self.counter}', operation=_operation(operation or 'UNKNOWN'), **kwargs)

    def parse(self, text: str, sql: str = '') -> PlanResult:
        text = text.strip()
        if not text: raise ValueError('执行计划内容为空')
        if self.dialect == 'dameng' and self._looks_dameng(text):
            root = self._dameng_table(text) if self._looks_dameng_table(text) else self._dameng(text)
        elif self.dialect in ('mysql', 'oceanbase_mysql') and self._looks_mysql(text): root = self._mysql(text)
        elif self.dialect in ('oceanbase_mysql', 'oceanbase_oracle') and '|' in text: root = self._oceanbase(text)
        elif self.dialect == 'oracle': root = self._oracle(text)
        elif self.dialect == 'postgresql': root = self._postgres(text)
        elif text.startswith(('{', '[')): root = self._json(text)
        else: root = self._generic(text)
        self._finish(root)
        return root

    @staticmethod
    def _looks_dameng(text: str) -> bool:
        if re.search(r'^\s*\d+\s+#?\s*[A-Z0-9_]+(?:\s+[A-Z0-9_]+)*\s*:\s*\[\s*[\d.]+\s*,\s*[\d.]+\s*,\s*[\d.]+\s*\]', text, re.M):
            return True
        return PlanParser._looks_dameng_table(text)

    @staticmethod
    def _looks_dameng_table(text: str) -> bool:
        return any(
            ('OPERATION' in line.upper() or '名称' in line)
            and ('COST' in line.upper() or '代价' in line or 'ROW' in line.upper() or '记录行数' in line)
            for line in text.splitlines()[:10]
        )

    @staticmethod
    def _dameng_object(extra: str):
        """从达梦补充信息中提取表名、别名与索引名，如 INDEX33555476(EMPLOYEE as E)。"""
        skip = {'exp_num', 'is_atom', 'info_bits', 'batch_exp_num', 'spl_info', 'use_clu_addr',
                'is_global', 'scan_type', 'key_num', 'key_null_equ', 'btr_scan', 'need_slct',
                'prejudge_iescn', 'slct_pushdown', 'key', 'access', 'filter', 'exp_cast', 'range'}
        table = alias = index = None
        for key, value in re.findall(r'([A-Za-z_][\w$]*)\s*\(([^()]*)\)', extra):
            if key.lower() in skip: continue
            value = value.strip()
            if not re.match(r'^[A-Za-z_$"][\w$".]*(\s+as\s+[A-Za-z_$][\w$]*)?$', value, re.I): continue
            parts = re.split(r'\s+as\s+', value, maxsplit=1, flags=re.I)
            table = parts[0]
            if len(parts) > 1: alias = parts[1]
            index = key
            break
        return table, alias, index

    @staticmethod
    def _dameng_predicates(text: str) -> dict:
        result = {}
        for line in text.splitlines():
            match = re.match(r'^\s*(\d+)\s*-\s*(access|filter)\s*\((.+)\)\s*$', line, re.I)
            if not match: continue
            seq, kind, cond = match.groups()
            result.setdefault(int(seq), []).append((kind.lower(), cond.strip()))
        return result

    def _dameng(self, text: str) -> PlanResult:
        """解析达梦 EXPLAIN 文本树：行首编号 + 缩进 + #OP: [代价, 行数, 字节]; 补充信息。"""
        node_re = re.compile(r'^\s*(\d+)\s+#?\s*(.+?)\s*:\s*\[\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)\s*\]\s*(.*)$')
        nodes = []
        for line in text.splitlines():
            match = node_re.match(line)
            if not match: continue
            seq, op, cost, rows, width, extra = match.groups()
            extra = extra.strip()
            table, alias, index = self._dameng_object(extra)
            node = self.node(op, table=table, alias=alias, cost=_float(cost), rows=_int(rows),
                key=index, extra=extra or None,
                raw={'seq': int(seq), 'cost': _float(cost), 'rows': _int(rows),
                     'bytes': _float(width), 'extra': extra})
            # 达梦文本计划的行首是节点编号，缩进体现在编号与 # 之间
            gap = re.match(r'^\s*\d+(\s*)', line)
            nodes.append((len(gap.group(1)) if gap else 0, node))
        if not nodes: raise ValueError('没有识别到达梦执行计划节点，请确认粘贴的是 EXPLAIN 输出的文本计划')
        predicates = self._dameng_predicates(text)
        for _, node in nodes:
            seq = (node.raw or {}).get('seq')
            for kind, cond in predicates.get(seq, []):
                if kind == 'filter': node.filter = cond
                else: node.access_predicate = cond
                node.extra = f'{node.extra}; ' if node.extra else ''
                node.extra += f'{kind}({cond})'
        root = nodes[0][1]
        stack = [(nodes[0][0], root)]
        for indent, node in nodes[1:]:
            while stack and indent <= stack[-1][0]: stack.pop()
            parent = stack[-1][1] if stack else root
            parent.children.append(node); node.parent_id = parent.id
            stack.append((indent, node))
        return self._result(root, 'dameng_text')

    def _dameng_table(self, text: str) -> PlanResult:
        """解析达梦 EXPLAIN FOR / 管理工具复制出的列式计划（含 LEVEL_ID 或中文表头）。"""
        lines = [line for line in text.splitlines() if line.strip() and not re.match(r'^[-+\s|]+$', line)]
        header_i = next((i for i, line in enumerate(lines[:10])
                         if ('OPERATION' in line.upper() or '名称' in line)
                         and ('COST' in line.upper() or '代价' in line or 'ROW' in line.upper() or '记录行数' in line)), -1)
        if header_i < 0: return self._generic(text)
        def split(line):
            return [c.strip() for c in line.strip().strip('|').split('|')] if '|' in line else re.split(r'\s{2,}', line.strip())
        headers = [h.upper().replace(' ', '_') for h in split(lines[header_i])]
        def pick(row, *keys):
            for key in keys:
                if key in row and row[key]: return row[key]
            return ''
        nodes = []
        for line in lines[header_i + 1:]:
            cells = split(line)
            if len(cells) < 2: continue
            row = {headers[i]: cells[i] for i in range(min(len(headers), len(cells)))}
            op = pick(row, 'OPERATION', '名称')
            if not op: continue
            table = pick(row, 'TAB_NAME', 'TABLE_NAME')
            idx = pick(row, 'IDX_NAME', 'INDEX_NAME')
            extra = pick(row, '附加信息', 'EXTRA', 'INFO')
            desc = pick(row, '描述', 'DESCRIPTION')
            if not table and extra:
                table, _, idx_from_extra = self._dameng_object(extra)
                if not idx: idx = idx_from_extra
            filt = pick(row, 'FILTER')
            join_cond = pick(row, 'JOIN_COND')
            advice = pick(row, 'ADVICE_INFO')
            node = self.node(op, table=table or None, key=idx or None,
                cost=_float(pick(row, 'COST', '代价')), rows=_int(pick(row, 'ROW_NUMS', 'ROWS', '记录行数')),
                filter=filt or None, access_predicate=join_cond or None,
                extra='; '.join(x for x in (extra, desc, filt, join_cond, advice) if x) or None, raw=row)
            nodes.append((_int(pick(row, 'LEVEL_ID')), node))
        if not nodes: raise ValueError('没有识别到达梦执行计划行')
        root = nodes[0][1]
        if all(level is not None for level, _ in nodes):
            stack = [(nodes[0][0], root)]
            for level, node in nodes[1:]:
                while stack and level <= stack[-1][0]: stack.pop()
                parent = stack[-1][1] if stack else root
                parent.children.append(node); node.parent_id = parent.id
                stack.append((level, node))
        else:
            prev = root
            for _, node in nodes[1:]:
                prev.children.append(node); node.parent_id = prev.id; prev = node
        return self._result(root, 'dameng_table')

    @staticmethod
    def _looks_mysql(text: str) -> bool:
        first = next((line for line in text.splitlines() if line.strip()), '')
        return 'table' in first.lower() and ('type' in first.lower() or 'select_type' in first.lower())

    @staticmethod
    def _cells(line: str) -> list[str]:
        return [cell.strip() for cell in line.strip().strip('|').split('|')]

    def _mysql(self, text: str) -> PlanResult:
        lines = [line for line in text.splitlines() if line.strip() and not re.match(r'^[-+\s]+$', line)]
        delimiter = '\t' if '\t' in lines[0] else None
        def split(line):
            return line.split('\t') if delimiter else re.split(r'\s{2,}', line.strip())
        headers = [h.strip().lower() for h in split(lines[0])]
        nodes = []
        for line in lines[1:]:
            values = split(line)
            row = {headers[i]: values[i].strip() if i < len(values) else '' for i in range(len(headers))}
            access = row.get('type', '')
            operation = 'TABLE ACCESS FULL' if access.upper() == 'ALL' else f'INDEX {access or "ACCESS"}'
            extra = row.get('Extra', row.get('extra', '')) or None
            possible = row.get('possible_keys')
            nodes.append(self.node(operation, table=row.get('table') or None, access_type=access or None,
                key=None if row.get('key') in ('', 'NULL', None) else row.get('key'),
                possible_keys=possible.split(',') if possible and possible != 'NULL' else [],
                rows=_int(row.get('rows')), filtered=_float(row.get('filtered')), extra=extra, raw=row))
        if not nodes: raise ValueError('没有识别到 MySQL 执行计划行，请保留表头和数据行')
        root = self.node('SELECT', children=nodes)
        for child in nodes: child.parent_id = root.id; child.depth = 1
        return self._result(root, 'mysql_text')

    def _oceanbase(self, text: str) -> PlanResult:
        lines = [line for line in text.splitlines() if line.strip() and not re.match(r'^\s*\|?[-+\s|]+\|?\s*$', line)]
        header_index = next((i for i, line in enumerate(lines) if 'OPERATOR' in line.upper()), -1)
        if header_index < 0: return self._generic(text)
        headers = [h.upper().replace(' ', '_') for h in self._cells(lines[header_index])]
        nodes = []
        for line in lines[header_index + 1:]:
            cells = self._cells(line)
            if len(cells) < 2: continue
            row = {headers[i]: cells[i] if i < len(cells) else '' for i in range(len(headers))}
            op = row.get('OPERATOR', '')
            if not op: continue
            nodes.append(self.node(op, table=row.get('NAME') or None, rows=_int(row.get('EST._ROWS', row.get('EST_ROWS'))),
                cost=_float(row.get('COST')), raw=row))
        if not nodes: raise ValueError('没有识别到 OceanBase 算子')
        root = nodes[0]
        # OceanBase 文本缩进体现父子关系，同一列中的前导空格不可丢失。
        raw_rows = [line for line in lines[header_index + 1:] if len(self._cells(line)) > 1 and self._cells(line)[1]]
        stack = [(0, root)]
        for index in range(1, len(nodes)):
            raw_op = self._cells(raw_rows[index])[1] if index < len(raw_rows) else nodes[index].operation
            indent = len(raw_op) - len(raw_op.lstrip())
            while stack and indent <= stack[-1][0]: stack.pop()
            parent = stack[-1][1] if stack else root
            parent.children.append(nodes[index]); nodes[index].parent_id = parent.id
            stack.append((indent, nodes[index]))
        return self._result(root, 'oceanbase_text')

    def _oracle(self, text: str) -> PlanResult:
        if '|' in text and 'Operation' in text:
            lines = [line for line in text.splitlines() if line.strip() and not re.match(r'^\s*[-+| ]+$', line)]
            header_i = next(i for i, line in enumerate(lines) if 'Operation' in line)
            headers = [h.strip().lower().replace(' ', '_') for h in self._cells(lines[header_i])]
            nodes = []
            for line in lines[header_i + 1:]:
                cells = self._cells(line)
                row = {headers[i]: cells[i] if i < len(cells) else '' for i in range(len(headers))}
                if not row.get('operation'): continue
                nodes.append(self.node(row['operation'].lstrip('* '), table=row.get('name') or None,
                    rows=_int(row.get('rows')), cost=_float(row.get('cost_(%cpu)', row.get('cost'))),
                    time_ms=self._oracle_time(row.get('time')), raw=row))
            if nodes:
                root = nodes[0]
                for child in nodes[1:]: root.children.append(child); child.parent_id = root.id
                return self._result(root, 'oracle_text')
        return self._generic(text)

    @staticmethod
    def _oracle_time(value):
        if not value: return None
        parts = value.split(':')
        try: return (int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])) * 1000
        except (ValueError, IndexError): return None

    def _postgres(self, text: str) -> PlanResult:
        nodes = []
        for line in text.splitlines():
            match = re.match(r'^(\s*)(?:->\s*)?(.+?)\s+\(cost=([\d.]+)\.\.([\d.]+)\s+rows=(\d+)\s+width=\d+\)(.*)$', line)
            if not match: continue
            indent, op, startup, total, rows, tail = match.groups()
            actual = re.search(r'actual time=([\d.]+)\.\.([\d.]+) rows=(\d+) loops=(\d+)', tail)
            node = self.node(op, rows=int(rows), cost=float(total),
                actual_rows=int(actual.group(3)) if actual else None,
                time_ms=float(actual.group(2)) if actual else None,
                loops=int(actual.group(4)) if actual else None, raw={'text': line.strip()})
            table = re.search(r'\bon\s+([\w.]+)', op)
            if table: node.table = table.group(1)
            nodes.append((len(indent), node))
        if not nodes: return self._generic(text)
        root = nodes[0][1]; stack = [(nodes[0][0], root)]
        for indent, node in nodes[1:]:
            while stack and indent <= stack[-1][0]: stack.pop()
            parent = stack[-1][1] if stack else root
            parent.children.append(node); node.parent_id = parent.id
            stack.append((indent, node))
        return self._result(root, 'postgres_text')

    def _json(self, text: str) -> PlanResult:
        try: data = json.loads(text)
        except json.JSONDecodeError as exc: raise ValueError(f'JSON 执行计划格式错误：{exc.msg}') from exc
        def convert(value, key='QUERY_BLOCK'):
            if isinstance(value, list):
                node = self.node(key)
                node.children = [convert(item, key) for item in value]
                return node
            if not isinstance(value, dict): return self.node(key)
            op = value.get('operation') or value.get('Operation') or value.get('Node Type') or key
            table = value.get('table') or value.get('relation') or value.get('Relation Name') or value.get('object_name')
            if isinstance(table, dict): table = table.get('table_name') or table.get('name')
            node = self.node(str(op), table=str(table) if table else None,
                rows=_int(value.get('rows') or value.get('Plan Rows') or value.get('cardinality')),
                cost=_float(value.get('cost') or value.get('Plan Total Cost')),
                actual_rows=_int(value.get('Actual Rows')), time_ms=_float(value.get('Actual Total Time')), raw=value)
            ignored = {'operation','Operation','Node Type','table','relation','Relation Name','rows','Plan Rows','cost','Plan Total Cost','Actual Rows','Actual Total Time'}
            for child_key, child in value.items():
                if child_key not in ignored and isinstance(child, (dict, list)):
                    node.children.append(convert(child, child_key))
            return node
        return self._result(convert(data), 'json')

    def _generic(self, text: str) -> PlanResult:
        nodes = []
        for line in text.splitlines():
            clean = line.strip().strip('|').strip()
            if not clean or re.match(r'^[-+\s|]+$', clean) or 'OPERATOR' in clean.upper() or 'Operation' in clean: continue
            clean = re.sub(r'^\|?\s*\*?\s*\d+\s*\|?', '', clean).strip()
            clean = re.sub(r'^->\s*', '', clean)
            if len(clean) < 2: continue
            nodes.append((len(line) - len(line.lstrip()), self.node(clean[:160], raw={'text': line})))
        if not nodes: raise ValueError('无法识别该执行计划，请检查数据库类型和计划格式')
        root = nodes[0][1]; stack = [(nodes[0][0], root)]
        for indent, node in nodes[1:]:
            while stack and indent <= stack[-1][0]: stack.pop()
            parent = stack[-1][1] if stack else root
            parent.children.append(node); node.parent_id = parent.id
            stack.append((indent, node))
        return self._result(root, 'generic_text')

    def _result(self, root: PlanNode, fmt: str) -> PlanResult:
        nodes = list(walk(root))
        costs = [n.cost for n in nodes if n.cost is not None]
        times = [n.time_ms for n in nodes if n.time_ms is not None]
        return PlanResult(dialect=self.dialect, format=fmt, root=root, node_count=len(nodes),
            total_cost=root.cost if root.cost is not None else (max(costs) if costs else None),
            total_time_ms=root.time_ms if root.time_ms is not None else (max(times) if times else None),
            has_actual=any(n.actual_rows is not None or n.time_ms is not None for n in nodes),
            tables=sorted({n.table for n in nodes if n.table}))

    def _finish(self, result: PlanResult):
        def assign(node, depth=0):
            node.depth = depth
            for child in node.children: child.parent_id = node.id; assign(child, depth + 1)
        assign(result.root)
        path = []
        current = result.root
        while current:
            current.critical_path = True; path.append(current.id)
            current = max(current.children, key=lambda n: n.cost or n.time_ms or n.rows or 0, default=None)
        result.critical_path = path

def walk(node: PlanNode) -> Iterable[PlanNode]:
    yield node
    for child in node.children: yield from walk(child)

def diagnose(plan: PlanResult, sql: str = '') -> list[Issue]:
    # 前端会先调 /parse 再调 /analyze，两次都会走到这里；先清空上一轮结果避免重复累加
    reset_diagnosis(plan)
    issues = []
    # 达梦统计信息过程需要模式名：优先用原始 SQL 里显式写的模式，取不到就用默认 SYSDBA。
    # 不输出 <模式名> 这类占位符——用户明确要求排查建议也按原始语句填好、不让手工补。
    try:
        from .sql_facts import parse_sql
        sql_schema = parse_sql(sql).schema
    except Exception:
        sql_schema = ''
    def add(node, severity, kind, title, description, suggestions):
        issue = Issue(id=f'i{len(issues)+1}', node_id=node.id, severity=severity, issue_type=kind,
                      title=title, description=description, suggestions=suggestions)
        issues.append(issue); node.issues.append(kind)
        for text in suggestions:
            if text not in node.suggestions: node.suggestions.append(text)
    for node in walk(plan.root):
        op = node.operation.upper()
        node.explanation = next((text for key, text in EXPLANATIONS.items() if key in op), '该算子负责执行计划中的一个处理步骤，可结合行数与成本判断开销。')
        if 'FULL_SCAN' in op or 'ACCESS_FULL' in op or op == 'ALL' or 'SEQ_SCAN' in op:
            level = 'high' if (node.rows or 0) >= 10000 else 'medium'
            node.warnings.append(f'该步骤预计扫描 {node.rows:,} 行。' if node.rows else '该步骤需要扫描整表。')
            add(node, level, 'full_table_scan', f'{node.table or "数据表"} 存在全表扫描',
                f'全表扫描会读取表中的大部分数据，而不是只定位目标行。{node.explanation}',
                ['检查 WHERE、JOIN 条件列是否有可用索引。', '结合表大小判断：小表全扫未必需要优化。', f'可为过滤列评估复合索引，并在测试环境验证：CREATE INDEX idx_name ON {node.table or "table_name"} (column_name);'])
        if node.access_type and node.access_type.upper() == 'ALL' and not node.key:
            add(node, 'high' if (node.rows or 0) > 10000 else 'medium', 'missing_index', '没有使用索引',
                '访问类型为 ALL 且 key 为空，说明这一步没有通过索引定位数据。',
                ['核对表结构里列类型是否一致，必要时建函数索引。', '为高频过滤列和连接列设计合适的复合索引。'])
        if node.extra and 'filesort' in node.extra.lower():
            add(node, 'high' if (node.rows or 0) > 100000 else 'medium', 'filesort', '需要额外排序（Using filesort）',
                '数据库无法直接按索引顺序返回结果，需要额外执行排序。数据量大时可能占用内存或磁盘。',
                ['建顺序匹配 ORDER BY 的复合索引，让数据库不必额外排序。', '调大排序缓冲区，避免排序刷到磁盘上。'])
        if node.extra and 'temporary' in node.extra.lower():
            add(node, 'medium', 'temporary_table', '使用了临时表', '中间结果需要写入临时表，常见于 GROUP BY、DISTINCT 或复杂子查询。',
                ['检查分组字段能否利用索引，或补覆盖索引。', '调大临时表空间/排序区参数，SQL 保持原样。'])
        if (node.rows or 0) >= 100000 and not any(i.node_id == node.id and i.issue_type == 'full_table_scan' for i in issues):
            add(node, 'medium', 'large_rows', '单步处理行数较多', f'该步骤预计处理 {node.rows:,} 行，放大的中间结果可能影响后续连接和排序。',
                ['更新统计信息，让优化器把过滤提前执行。', '检查连接键和过滤列的索引选择性。'])
        if node.filtered is not None and node.filtered < 10 and (node.rows or 0) > 1000:
            add(node, 'medium', 'poor_selectivity', '扫描后保留的数据比例较低', f'预计扫描 {node.rows:,} 行，仅约 {node.filtered}% 满足条件，可能存在大量无效读取。',
                ['优先为高选择性过滤条件建立索引。', '确认统计信息是否及时更新。'])
        if node.cost is not None and node.cost > 10000:
            node.warnings.append(f'优化器估算成本为 {node.cost:,.0f}，属于当前计划中的高成本步骤。')
        if node.actual_rows is not None and node.rows:
            ratio = max(node.actual_rows, 1) / max(node.rows, 1)
            if ratio > 100 or ratio < .01:
                add(node, 'high', 'estimate_deviation', '预估行数与实际行数差异很大',
                    f'预估 {node.rows:,} 行，实际 {node.actual_rows:,} 行。优化器可能基于错误基数选择了不合适的连接方式。',
                    ['更新表和索引统计信息后重新检查计划。', '检查关联列数据分布、空值和倾斜情况。'])
        if plan.dialect == 'dameng':
            _diagnose_dameng(node, add, sql_schema)
        node.severity = 'info'
        related = [i for i in issues if i.node_id == node.id]
        if related: node.severity = max((i.severity for i in related), key=lambda s: SEVERITY_RANK[s])
    for node in walk(plan.root):
        child_levels = [c.severity for c in node.children]
        if child_levels and SEVERITY_RANK[node.severity] < max(SEVERITY_RANK[s] for s in child_levels):
            node.severity = max(child_levels, key=lambda s: SEVERITY_RANK[s])
    # 严重程度汇总完成后，给每一步下结论：正常 / 要留意 / 异常，并配大白话的原因与改法
    for node in walk(plan.root):
        own = [i for i in issues if i.node_id == node.id]
        own_high = any(i.severity in ('critical', 'high') for i in own)
        worst = max(own, key=lambda i: SEVERITY_RANK[i.severity], default=None)
        kind = worst.issue_type if worst else ''
        if own_high:
            node.status = 'abnormal'
            node.plain_reason = VERDICT_REASON.get(kind, '这一步开销偏大，拖慢了整条查询。')
            node.plain_fix = VERDICT_FIX.get(kind, '先看看能不能让这步少读些数据。')
        elif own or node.severity in ('critical', 'high'):
            node.status = 'attention'
            if worst:
                node.plain_reason = VERDICT_REASON.get(kind, '这一步有些开销，值得留意。')
                node.plain_fix = VERDICT_FIX.get(kind, '先记下这步，改完主要问题再看它。')
        node.plain_explanation = _plain_note(node, own_high)
    issues.sort(key=lambda i: SEVERITY_RANK[i.severity], reverse=True)
    return issues

def _diagnose_dameng(node: PlanNode, add, sql_schema: str = '') -> None:
    # 模式名按原始 SQL 填好；SQL 没写模式名时用达梦默认 SYSDBA，不输出 <模式名> 占位符
    schema = sql_schema or 'SYSDBA'
    """达梦 DM8 执行计划规则诊断，按算子与补充信息识别常见瓶颈。"""
    op = node.operation.upper()
    raw = node.raw or {}
    extra = ' '.join(str(v) for v in (node.extra, node.filter, node.access_predicate,
        raw.get('FILTER'), raw.get('JOIN_COND'), raw.get('ADVICE_INFO')) if v)
    if 'CSCN2' in op or 'CSCN' in op or 'CLUSTER_SCAN' in op:
        level = 'high' if (node.rows or 0) >= 10000 else 'medium'
        node.warnings.append(f'该步骤预计扫描 {node.rows:,} 行。' if node.rows else '该步骤通过聚集索引全表扫描。')
        add(node, level, 'full_table_scan', f'{node.table or "数据表"} 存在全表扫描（CSCN2）',
            '达梦通过聚集索引全扫描读取整张表，大表上通常是主要 IO 来源。' + (node.explanation or ''),
            ['检查 WHERE、JOIN 条件列是否有可用二级索引，并确认列类型一致。',
             f'统计信息过期也会导致选择全表扫描，可在测试环境执行：CALL SP_TAB_INDEX_STAT_INIT(\'{schema}\', \'{node.table or "表名"}\');' + ('' if sql_schema else '（未写模式名时按默认模式 SYSDBA，若表在其他模式请改成实际模式名）'),
             '结合表大小判断：小表全扫可以接受，无需强行加索引。'])
    if 'EXP_CAST' in extra.upper():
        add(node, 'high', 'implicit_cast', '存在隐式类型转换（exp_cast）',
            '执行条件中出现 exp_cast，说明列与比较值或连接列类型不一致，可能导致索引失效。',
            ['核对连接两侧或过滤列与常量的数据类型，保持一致。',
             '重点检查字符列与数字比较、日期与字符串比较等常见隐式转换场景。'])
    if 'SLCT2' in op and 'SLCT_PUSHDOWN(0)' in extra.upper():
        add(node, 'medium', 'predicate_not_pushed', '过滤条件未下推到扫描层',
            'SLCT2 的 slct_pushdown(0) 表示过滤条件未下推到扫描层，前序步骤会读取更多行。',
            ['检查谓词能否下推到索引扫描（SSEK2 / CSEK2）。', '确认过滤列统计信息与索引有效性。'])
    if 'BLKUP2' in op and (node.rows or 0) >= 10000:
        add(node, 'medium', 'bookmark_lookup', '大量二级索引回表',
            f'该步骤预计回表 {node.rows:,} 次，离散回表会带来较多随机 IO。',
            ['评估建立覆盖索引以减少回表。', '若回表开销持续偏高，可结合表访问模式评估聚集索引设计。'])
    if 'SORT' in op and (node.rows or 0) >= 10000:
        add(node, 'medium', 'sort_cost', '排序步骤处理行数较多',
            f'SORT 算子预计处理 {node.rows:,} 行，数据量大时可能占用排序区甚至刷盘。',
            ['让 ORDER BY 顺序与索引顺序一致以消除排序。', '核对 SORT_BUF_SIZE，尽量避免磁盘排序；先过滤再排序。'])
    if 'HAGR2' in op and (node.rows or 0) >= 10000:
        add(node, 'medium', 'hash_aggregate', '哈希分组聚集开销较高',
            f'该步骤预计分组 {node.rows:,} 行，需关注哈希内存与临时表空间。',
            ['检查 GROUP BY 列是否有可用索引，能走 SAGR2 流式分组通常更优。', '尽早过滤参与分组的数据量。'])
    if 'SSCN' in op and (node.rows or 0) >= 100000:
        add(node, 'low', 'index_full_scan', '二级索引全扫描',
            f'该步骤扫描整个二级索引（预计 {node.rows:,} 行），需确认是否为覆盖索引扫描。',
            ['若只需要少量行，检查是否可以使用 SSEK2 范围扫描。', '若查询列已被索引覆盖，可评估是否消除回表。'])
    if 'HASH2' in op and (node.rows or 0) >= 100000:
        add(node, 'medium', 'hash_join_memory', '哈希连接处理行数较多',
            f'哈希连接预计输出 {node.rows:,} 行，构建哈希表可能占用较多内存。',
            ['确认驱动侧结果集是否可通过过滤缩小。', '核对连接列统计信息与数据类型，避免 exp_cast。'])
    advice = str(raw.get('ADVICE_INFO') or '').strip()
    if advice and advice.upper() not in ('NULL', 'NONE'):
        node.warnings.append(f'优化器索引建议：{advice}')


def rule_report(plan: PlanResult, issues: list[Issue], sql: str, queries: list | None = None) -> str:
    counts = {level: sum(i.severity == level for i in issues) for level in ('critical','high','medium','low','info')}
    abnormal = [n for n in walk(plan.root) if n.status == 'abnormal']
    attention = [n for n in walk(plan.root) if n.status == 'attention']
    verdict = '这份计划有明显问题，需要改' if abnormal else ('这份计划大体正常，有几处要留意' if attention else '这份计划没发现明显问题')
    lines = ['## 一句话结论', '', f'**{verdict}**。共 {plan.node_count} 步，其中异常 {len(abnormal)} 步、要留意 {len(attention)} 步。', '']
    if abnormal:
        first = abnormal[0]
        lines += [f'最该先改的是 **{first.operation}**：{first.plain_reason} {first.plain_fix}', '']
    lines += ['## 执行计划概览', '', f'该计划共 **{plan.node_count} 个步骤**，识别到 **{len(plan.tables)} 张表**。' + (f'优化器总成本约为 **{plan.total_cost:,.2f}**。' if plan.total_cost is not None else ''), '',
        f'规则诊断发现：严重 {counts["critical"]} 项，高风险 {counts["high"]} 项，需关注 {counts["medium"]} 项。', '']
    lines += ['## 主要问题与原因', '']
    if not issues: lines += ['未发现明显的规则风险。仍需结合真实数据量、业务响应时间和资源使用情况判断。', '']
    for index, issue in enumerate(issues, 1):
        lines += [f'### {index}. {issue.title}', '', issue.description, ''] + [f'- {s}' for s in issue.suggestions] + ['']
    lines += ['## 每一步在做什么（大白话）', '']
    for index, node in enumerate(walk(plan.root), 1):
        lines.append(f'{index}. **{node.operation}**：{node.plain_explanation or node.explanation}')
    lines += ['', '## DBA 处理顺序（先不动 SQL）', '', '1. 先看标「异常」的那几步，它们最影响速度。',
              '2. 优先走数据库侧手段：补索引 / 覆盖索引 → 更新统计信息 → 调整排序、哈希内存参数 → 核对表结构。',
              '3. 每改一样就在测试库重跑一次计划，对比前后快慢。',
              '4. 以上都做过仍不行，才考虑改 SQL 或加提示，且放到最后。', '']
    # 把可执行的排查 SQL 也写进报告：拿着查询结果连同「交给 AI 的上下文」一起分析
    if queries:
        lines += ['## 针对异常点的排查 SQL（取证据用）', '',
                  '> 已按原始 SQL 里的真实表名、条件列与 WHERE 条件生成，可直接执行，无需替换占位符；把结果按编号粘到「交给 AI 的上下文」里。', '']
        for q in queries:
            tag = '只读排查' if q.category == 'query' else '需 DBA 确认后执行'
            lines += [f'### {q.id} · {q.title}（{tag}）', '', q.purpose, '', '```sql', q.sql, '```', '',
                      f'结果怎么看：{q.how_to_read}']
            if q.caution: lines += [f'注意：{q.caution}']
            lines.append('')
    lines += ['> 当前报告由本地规则生成，建议均以「不改 SQL」为优先。配置大模型后，报告会更贴近这条 SQL 的实际情况。']
    return '\n'.join(lines)

def analyze_plan(plan: PlanResult, sql: str, model: str | None = None, detail: str = '详细', language: str = '中文', custom_prompt: str = '', web: bool = False, plan_text: str = '') -> AnalysisResult:
    issues = diagnose(plan, sql)
    # 排查 SQL 与「交给 AI 的完整上下文」同源生成：本项目的大模型和旁边那个 AI 看到的是同一份背景
    from .dba_sql import build_diagnostic_queries, build_ai_context, build_context_for_llm, build_step_contexts
    queries = build_diagnostic_queries(plan, issues, sql)
    ai_context = build_ai_context(plan, issues, sql, queries, plan_text)
    step_contexts = build_step_contexts(plan, issues, sql, plan_text)
    settings = get_settings()
    selected_model = model or settings.default_model
    summary = {level: sum(i.severity == level for i in issues) for level in ('critical','high','medium','low','info')}
    base = rule_report(plan, issues, sql, queries)
    web_sources = []
    if web and settings.search_api_key:
        from .rag import web_search
        try: web_sources = web_search(f'{plan.dialect} SQL 执行计划 全表扫描 filesort 优化', settings.search_top_n)
        except Exception: web_sources = []
    if not settings.api_key:
        return AnalysisResult(issues=issues, severity_summary=summary, report=base, model_name='本地规则引擎',
                              web_sources=web_sources, rule_based=True, diagnostic_queries=queries, ai_context=ai_context,
            step_contexts=step_contexts)
    try:
        from .rag import create_llm
        # 生成报告是长请求：推理模型（如 deepseek-v4-pro）会先产出很长的思考链，
        # 单次就可能接近两分钟。这里把超时压到 90 秒、只重试 1 次，
        # 避免 settings.timeout × max_retries 叠加成好几分钟的空转；
        # 真超时就走下面的 except 回退到本地规则报告，页面不会一直转圈。
        llm = create_llm(selected_model, timeout=min(settings.timeout, 90), max_retries=1)
        plan_steps = [{'id': n.id, 'operation': n.operation, 'table': n.table, 'rows': n.rows, 'cost': n.cost, 'status': n.status, 'plain_explanation': n.plain_explanation, 'plain_reason': n.plain_reason, 'plain_fix': n.plain_fix} for n in walk(plan.root)]
        prompt = f'''你是给完全不懂执行计划的 DBA 看计划的老师。请用{language}写一份{detail}的 Markdown 报告，全程用最简单的大白话和日常生活比喻，不要堆术语；遇到非说不可的专业词，先用一句人话解释它。
要求包含：1. 一句话结论：这份计划正常还是有异常、慢在哪、要不要紧；2. 逐步体检：按步骤编号，每步先标明「正常 / 要留意 / 异常」，再用一句大白话说明它在干什么，异常的步补上「为什么」和「DBA 怎么做」（直接采用给出的 status、plain_explanation、plain_reason、plain_fix，不要另造术语）；3. DBA 处理顺序：优先给不需要改 SQL 的手段（补索引、覆盖索引、更新统计信息、调整内存参数、核对表结构），写成能照着做的具体动作，可直接引用下方上下文包里的排查 SQL；SQL 改写只在最后作为「实在不行再考虑」单列一条并明确标注；4. 改完怎么对比验证快慢。不要编造实际耗时或数据，不要建议直接在生产执行未验证的变更。

以下是完整背景（执行计划体检上下文包，与交给旁边 AI 的那份完全一致），请严格依据它分析，不要脱离上下文另造结论：
{build_context_for_llm(ai_context)}

数据库：{plan.dialect}
计划步骤（结构化）：{json.dumps(plan_steps, ensure_ascii=False)}
本地规则问题：{json.dumps([i.model_dump() for i in issues], ensure_ascii=False)}
联网资料：{json.dumps(web_sources, ensure_ascii=False)}
额外要求：{custom_prompt or settings.custom_system_prompt}'''
        response = llm.invoke(prompt)
        content = response.content if isinstance(response.content, str) else json.dumps(response.content, ensure_ascii=False)
        usage = getattr(response, 'usage_metadata', {}) or {}
        return AnalysisResult(issues=issues, severity_summary=summary, report=content,
            model_name=selected_model, tokens_used=usage.get('total_tokens'), web_sources=web_sources,
            rule_based=False, diagnostic_queries=queries, ai_context=ai_context,
            step_contexts=step_contexts)
    except Exception as exc:
        return AnalysisResult(issues=issues, severity_summary=summary,
            report=base + f'\n\n> AI 报告未生成（超时或服务不可用）：{str(exc)[:300]}。已自动回退到本地规则报告，上面的结论与排查 SQL 照常可用；可在设置里把默认模型换成响应更快的模型后重试。',
            model_name='本地规则引擎', web_sources=web_sources, rule_based=True,
            diagnostic_queries=queries, ai_context=ai_context, step_contexts=step_contexts)

def _guard_single_statement(sql: str) -> None:
    cleaned = re.sub(r'--[^\n]*', '', sql)
    cleaned = re.sub(r'/\*.*?\*/', '', cleaned, flags=re.S)
    if ';' in cleaned.rstrip().rstrip(';'):
        raise ValueError('自动获取仅支持单条 SQL，禁止多语句拼接')


def _dameng_explain_for_text(cols: list[str], rows: list) -> str:
    """把达梦 EXPLAIN FOR 的结构化结果集整理成统一文本计划，便于复用解析器。"""
    index = {str(name).upper(): i for i, name in enumerate(cols)}
    def get(row, *names, default=''):
        for name in names:
            pos = index.get(name)
            if pos is not None and pos < len(row) and row[pos] is not None:
                return str(row[pos]).strip()
        return default
    lines = []
    for seq, row in enumerate(rows, 1):
        level = _int(get(row, 'LEVEL_ID')) or 0
        op = get(row, 'OPERATION')
        if not op: continue
        tab = get(row, 'TAB_NAME')
        idx = get(row, 'IDX_NAME')
        extras = []
        if tab and idx: extras.append(f'{idx}({tab})')
        elif tab: extras.append(f'({tab})')
        elif idx: extras.append(f'{idx}()')
        for name, prefix in (('SCAN_TYPE', 'scan_type'), ('SCAN_RANGE', 'scan_range')):
            value = get(row, name)
            if value: extras.append(f'{prefix}({value})' if prefix == 'scan_type' else f'{prefix}[{value}]')
        for name, prefix in (('FILTER', 'filter'), ('JOIN_COND', 'join'), ('ADVICE_INFO', 'advice')):
            value = get(row, name)
            if value: extras.append(f'{prefix}({value})')
        line = f"{seq}  {'  ' * level}#{op}: [{get(row, 'COST', default='0')}, {get(row, 'ROW_NUMS', default='0')}, {get(row, 'BYTES', default='0')}]"
        if extras: line += '; ' + ', '.join(extras)
        lines.append(line)
    return '\n'.join(lines)


def fetch_explain(dialect: str, sql: str, conn: SqlConnection) -> str:
    if not sql.strip(): raise ValueError('SQL 不能为空')
    if dialect == 'dameng':
        _guard_single_statement(sql)
        try: import dmPython
        except ImportError as exc: raise ValueError('达梦自动获取需要安装 dmPython 及对应 DPI 动态库（默认端口 5236）；也可直接粘贴 EXPLAIN 文本计划') from exc
        # 与向量库保持一致：显式指定 UTF-8 本地编码（local_code=1），
        # 否则 dmPython 在 Windows 上按 GBK 编码 SQL 文本，含 ©/emoji/生僻字时会抛 UnicodeEncodeError。
        # 老版本驱动不认识该参数时退回默认编码。
        try:
            db = dmPython.connect(user=conn.username, password=conn.password, server=conn.host,
                port=conn.port, autoCommit=False, login_timeout=8000, local_code=1)
        except (TypeError, ValueError):
            db = dmPython.connect(user=conn.username, password=conn.password, server=conn.host,
                port=conn.port, autoCommit=False, login_timeout=8000)
        try:
            cursor = db.cursor()
            try:
                cursor.execute('EXPLAIN FOR ' + sql)
                cols = [str(item[0]) for item in (cursor.description or [])]
                rows = cursor.fetchall() or []
                if 'OPERATION' in [c.upper() for c in cols] and 'LEVEL_ID' in [c.upper() for c in cols]:
                    return _dameng_explain_for_text(cols, rows)
            except Exception:
                pass
            cursor.execute('EXPLAIN ' + sql)
            rows = cursor.fetchall() or []
            text = '\n'.join(' '.join(str(c) for c in row if c is not None).strip() for row in rows).strip()
            if text: return text
            explain = getattr(db, 'explain', None)
            if callable(explain):
                value = explain(sql)
                return value if isinstance(value, str) else '\n'.join(str(item) for item in value)
            raise ValueError('未获取到达梦执行计划输出，请检查 SQL 语法或粘贴 EXPLAIN 文本')
        finally:
            try: db.rollback()
            except Exception: pass
            try: db.close()
            except Exception: pass
    if dialect in ('mysql', 'oceanbase_mysql'):
        try: import pymysql
        except ImportError as exc: raise ValueError('请安装 pymysql 后使用自动获取') from exc
        db = pymysql.connect(host=conn.host, port=conn.port, user=conn.username, password=conn.password,
            database=conn.database, connect_timeout=8, read_timeout=30, charset='utf8mb4', autocommit=False)
        try:
            with db.cursor() as cursor:
                cursor.execute('SET SESSION TRANSACTION READ ONLY') if dialect == 'mysql' else None
                cursor.execute('EXPLAIN ' + sql)
                headers = [item[0] for item in cursor.description]
                lines = ['\t'.join(headers)] + ['\t'.join('NULL' if value is None else str(value) for value in row) for row in cursor.fetchall()]
                return '\n'.join(lines)
        finally: db.close()
    if dialect == 'postgresql':
        try: import psycopg
        except ImportError as exc: raise ValueError('PostgreSQL 自动获取需要安装 psycopg') from exc
        with psycopg.connect(host=conn.host, port=conn.port, user=conn.username, password=conn.password, dbname=conn.database, connect_timeout=8) as db:
            with db.cursor() as cursor:
                cursor.execute('EXPLAIN ' + sql)
                return '\n'.join(row[0] for row in cursor.fetchall())
    raise ValueError('Oracle / OceanBase Oracle 请使用 EXPLAIN PLAN 后粘贴计划文本；当前自动获取支持 MySQL、OceanBase MySQL 和 PostgreSQL')
