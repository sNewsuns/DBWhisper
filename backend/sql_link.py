"""把执行计划的每一步「指回」原始 SQL 的对应片段。

给看不懂执行计划的人用：他最想知道的是「计划里这一大堆步骤，到底在干我写的哪句话」。
本模块按算子名判断这一步主要在干哪一段 SQL 的活，然后把那段原文取出来，
配一句大白话说明。前端拿到后会在完整 SQL 上把这几段高亮出来。

原则：
- 只从原始 SQL 里取原文，不编造、不改写、不猜对象名；
- 一步最多指向 3 段，避免整条 SQL 全被标黄，反而看不出重点；
- 认不出来就退到 FROM / WHERE / SELECT / 整条 SQL，保证「指向原始的那部分」始终有内容。
"""
from __future__ import annotations

from .schemas import PlanNode, SqlLink
from .sql_facts import SqlFacts

# 子句 → 界面上显示的中文名
CLAUSE_LABEL = {
    'SELECT': 'SELECT 要查的列',
    'FROM': 'FROM 表名',
    'JOIN': 'JOIN 关联表与关联条件',
    'WHERE': 'WHERE 过滤条件',
    'GROUP BY': 'GROUP BY 分组',
    'ORDER BY': 'ORDER BY 排序',
    'HAVING': 'HAVING 分组后过滤',
    'LIMIT': 'LIMIT 返回行数',
    'OFFSET': 'OFFSET 跳过行数',
    'FETCH': 'FETCH 返回行数',
    'UNION': 'UNION 合并结果',
    'UNION ALL': 'UNION ALL 合并结果',
}

# 子句 → 一句大白话：这一步就是在干你写的这段
CLAUSE_NOTE = {
    'SELECT': '这一步只挑出你写的这几列，别的列不取。',
    'FROM': '数据库从你写的这张表里开始取数据。',
    'JOIN': '这一步把两张表按你写的关联条件拼起来。',
    'WHERE': '这一步就是在按你写的条件，挑出符合的行。',
    'GROUP BY': '这一步在按你写的分组字段做汇总。',
    'ORDER BY': '这一步在给你写的排序字段排队。',
    'HAVING': '这一步在汇总之后，再按你写的条件挑一遍。',
    'LIMIT': '这一步按你写的行数上限，只留最前面几条。',
    'OFFSET': '这一步按你写的行数，先跳过前面几条。',
    'FETCH': '这一步按你写的行数上限，只留最前面几条。',
    'UNION': '这一步把两段查询结果合到一起。',
    'UNION ALL': '这一步把两段查询结果合到一起（重复行也留着）。',
}

# 算子 → 主要对应的 SQL 子句（按优先顺序，能取到几段就给几段）
# 用「最长键优先」匹配，和 sql_engine._plain_base 的口径保持一致。
OP_CLAUSES: dict[str, tuple[str, ...]] = {
    # 达梦 DM8/DM9 常见算子
    'CSCN2': ('FROM', 'WHERE'),
    'CSEK2': ('FROM', 'WHERE'),
    'SSEK2': ('WHERE', 'FROM'),
    'SSCN': ('WHERE', 'FROM'),
    'BLKUP2': ('SELECT', 'FROM'),
    'SLCT2': ('WHERE',),
    'PRJT2': ('SELECT',),
    'NSET2': ('SELECT', 'LIMIT'),
    'TOPN2': ('LIMIT', 'ORDER BY'),
    'SORT3': ('ORDER BY', 'GROUP BY'),
    'SORT2': ('ORDER BY', 'GROUP BY'),
    'HAGR2': ('GROUP BY', 'SELECT'),
    'SAGR2': ('GROUP BY', 'SELECT'),
    'AAGR2': ('SELECT', 'GROUP BY'),
    'FAGR2': ('SELECT',),
    'HASH2_INNER_JOIN': ('JOIN', 'FROM'),
    'NEST_LOOP_INDEX_JOIN2': ('JOIN', 'FROM'),
    'NEST_LOOP_JOIN2': ('JOIN', 'FROM'),
    'HASH2': ('JOIN', 'FROM'),
    'SEMI': ('JOIN', 'WHERE'),
    'ANTI': ('JOIN', 'WHERE'),
    # 通用 / MySQL / Oracle / PG 算子
    'TABLE_ACCESS_FULL': ('FROM', 'WHERE'),
    'TABLE_FULL_SCAN': ('FROM', 'WHERE'),
    'TABLE_RANGE_GET': ('WHERE', 'FROM'),
    'TABLE_GET': ('WHERE', 'FROM'),
    'INDEX_SCAN': ('WHERE', 'FROM'),
    'SEQ_SCAN': ('FROM', 'WHERE'),
    'TABLE_SCAN': ('FROM', 'WHERE'),
    'SORT_MERGE_JOIN': ('JOIN', 'ORDER BY'),
    'NESTED_LOOP_JOIN': ('JOIN', 'FROM'),
    'HASH_JOIN': ('JOIN', 'FROM'),
    'MERGE_JOIN': ('JOIN', 'ORDER BY'),
    'MATERIALIZED_VIEW': ('FROM',),
    'AGGREGATE': ('GROUP BY', 'SELECT'),
    'PROJECTION': ('SELECT',),
    'TEMP_TABLE': ('GROUP BY', 'ORDER BY'),
    'PX_COORDINATOR': ('SELECT',),
    'EXCHANGE': ('SELECT',),
    'DISTRIBUTED': ('SELECT',),
    'FILTER': ('WHERE',),
    'SORT': ('ORDER BY', 'GROUP BY'),
    'LIMIT': ('LIMIT',),
    'JOIN': ('JOIN', 'FROM'),
    'SCAN': ('FROM', 'WHERE'),
    'ALL': ('FROM',),
}

# 认不出算子时的兜底顺序：先指 FROM（哪张表），再 WHERE（什么条件），最后 SELECT（要哪些列）
FALLBACK_CLAUSES = ('FROM', 'WHERE', 'SELECT', 'ORDER BY', 'GROUP BY', 'JOIN', 'LIMIT')


def clauses_for(operation: str) -> tuple[str, ...]:
    """按算子名给出它主要对应的子句；认不出就返回兜底顺序。"""
    op = (operation or '').upper()
    for key in sorted(OP_CLAUSES, key=lambda k: -len(k)):
        if key in op:
            return OP_CLAUSES[key]
    return FALLBACK_CLAUSES


def link_for_node(node: PlanNode, facts: SqlFacts, sql: str = '') -> list[SqlLink]:
    """给单个步骤生成「对应原始 SQL 哪几段」的清单，供界面高亮与说明。"""
    names = clauses_for(node.operation)
    links: list[SqlLink] = []
    seen: set[str] = set()
    for name in names:
        for text in facts.clauses.get(name, []):
            if not text or text in seen:
                continue
            seen.add(text)
            links.append(SqlLink(part=CLAUSE_LABEL.get(name, name), text=text,
                                 note=CLAUSE_NOTE.get(name, '这一步在执行你写的这一段。')))
    if not links:
        # 连表名都没解析出来时，指向整条 SQL，至少让人知道这一步在这条语句里
        whole = (sql or facts.original_sql or '').strip().rstrip(';')
        if whole:
            links.append(SqlLink(part='整条原始 SQL', text=whole,
                                 note='这一步在执行你写的整条语句。'))
    return links[:3]


def format_sql_links(links: list[SqlLink]) -> str:
    """把指向清单拼成一段 Markdown，供「复制给旁边 AI」的消息使用。

    前端直接取 StepContext.sql_link_text 插入消息，后端 build_step_ai_message 也用它，
    两边口径因此完全一致，不会出现界面和 AI 看到两份不同的说明。
    """
    if not links:
        return ''
    lines = ['### 这一步对应原始 SQL 的哪几段', '',
             '> 下面每一段都摘自原始 SQL 原文，说明计划里这一步在干你写的哪句话。', '']
    for index, link in enumerate(links, 1):
        lines += [f'{index}. **{link.part}**：{link.note}', '', '```sql', link.text, '```', '']
    return '\n'.join(lines)
