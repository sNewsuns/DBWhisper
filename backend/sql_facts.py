"""从「原始 SQL」里读出真实对象信息，供排查 SQL 直接填好表名、列名与 WHERE 条件。

用户明确要求：排查 SQL 必须依据他的原始语句生成，能拿到表名的直接填好，
不要留 <模式名> / <条件列> 这类占位符让他手工补，也不要给通用清单。
本模块用轻量正则做结构化提取，不依赖第三方 SQL 解析器，覆盖日常 DML/DQL：

- 表与模式：FROM / JOIN / UPDATE / INTO 后面的对象，识别 schema.table 与别名；
- 条件：WHERE 原文（可原样复用到 COUNT 查询）与条件列名；
- 列：ORDER BY / GROUP BY / SELECT / JOIN ON 里出现的列名；
- 大小写：达梦、Oracle 的兼容数据字典里对象名默认大写，MySQL/PG 保持原样。

注意：字符串字面量会被等长替换为空格再做关键字切分，保证掩码文本与原文
下标一致，切出来的 WHERE 片段仍可直接用于查询。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

# 关键字（切分表列表、列名时用来排除）
_STOP_WORDS = {
    'WHERE', 'ON', 'AND', 'OR', 'NOT', 'IN', 'IS', 'NULL', 'LIKE', 'BETWEEN',
    'GROUP', 'ORDER', 'BY', 'HAVING', 'LIMIT', 'OFFSET', 'FETCH', 'FIRST',
    'NEXT', 'ROWS', 'ONLY', 'AS', 'ASC', 'DESC', 'NULLS', 'LAST', 'LEFT',
    'RIGHT', 'INNER', 'OUTER', 'FULL', 'CROSS', 'JOIN', 'SELECT', 'FROM',
    'DISTINCT', 'UNION', 'ALL', 'CASE', 'WHEN', 'THEN', 'ELSE', 'END',
    'TRUE', 'FALSE', 'TOP', 'SET', 'VALUES', 'WITH', 'PARTITION', 'OVER',
}
_IDENT = re.compile(r'^[A-Za-z_][A-Za-z0-9_$#]*$')

# 子句关键字：用来把原始 SQL 切成「一段段连续原文」，供执行计划某一步指回对应的 SQL 片段。
# 掩码文本与原文等长，所以在掩码上定位到的下标可以直接用来切原文，字符串字面量内容得以保留。
_CLAUSE_KW = re.compile(
    r'\b(SELECT|FROM|(?:(?:LEFT|RIGHT|INNER|FULL|CROSS)\s+(?:OUTER\s+)?)?JOIN|WHERE|GROUP\s+BY|'
    r'ORDER\s+BY|HAVING|LIMIT|OFFSET|FETCH|UNION(?:\s+ALL)?|ON)\b',
    re.I)


def extract_clauses(raw: str, masked: str) -> dict[str, list[str]]:
    """按关键字把原始 SQL 切成连续的原文片段，返回 {子句名: [片段, ...]}。

    例如 ``SELECT ... FROM orders o WHERE o.status='PAID' ORDER BY ...`` 会切出
    ``SELECT`` / ``FROM`` / ``WHERE`` / ``ORDER BY`` 四段；每段都是原文的子串，
    前端可直接用 indexOf 定位并高亮，不需要再做解析。
    ``JOIN ... ON ...`` 合并成一段，否则关联条件会被单独切走，指向就不完整了。
    """
    marks = []
    for m in _CLAUSE_KW.finditer(masked):
        name = re.sub(r'\s+', ' ', m.group(1).upper()).strip()
        # LEFT JOIN / INNER JOIN 等都归到 JOIN 段，避免修饰词被切进上一段（FROM）
        marks.append((m.start(), 'JOIN' if 'JOIN' in name else name))
    spans: list[tuple[int, int, str]] = []
    for index, (start, name) in enumerate(marks):
        end = marks[index + 1][0] if index + 1 < len(marks) else len(raw)
        if name == 'ON' and spans and spans[-1][2] == 'JOIN':
            spans[-1] = (spans[-1][0], end, 'JOIN')
            continue
        spans.append((start, end, name))
    out: dict[str, list[str]] = {}
    for start, end, name in spans:
        text = raw[start:end].strip()
        if text:
            out.setdefault(name, []).append(text)
    return out


def _mask(sql: str) -> str:
    """把字符串字面量内部替换成等长空格，避免 'ORDER BY' 这类内容干扰关键字匹配。"""
    out = re.sub(r'/\*.*?\*/', lambda m: ' ' * len(m.group()), sql, flags=re.S)
    out = re.sub(r'--[^\n]*', lambda m: ' ' * len(m.group()), out)
    out = re.sub(r"'(?:[^']|'')*'", lambda m: "'" + ' ' * (len(m.group()) - 2) + "'", out)
    out = re.sub(r'"(?:[^"]|"")*"', lambda m: '"' + ' ' * (len(m.group()) - 2) + '"', out)
    return out


def _ident(name: str) -> str:
    """只保留合法标识符片段，防止把 SQL 片段拼进排查语句造成语法/注入问题。"""
    value = str(name or '').split('.')[-1].strip('"`[] ')
    return value if _IDENT.match(value) else ''


def _columns(fragment: str, pattern: re.Pattern) -> list[str]:
    """从 SQL 片段里抓列名（允许 alias.col），去重保序，排除关键字与函数。"""
    result: list[str] = []
    for match in pattern.finditer(fragment):
        raw = match.group(1) if match.lastindex else match.group(0)
        name = _ident(raw)
        if not name or name.upper() in _STOP_WORDS or name in result:
            continue
        result.append(name)
    return result


@dataclass
class TableRef:
    name: str
    schema: str = ''
    alias: str = ''


@dataclass
class SqlFacts:
    """一条原始 SQL 的结构化要点；所有字段都来自 SQL 文本，不含猜测值。"""
    original_sql: str = ''
    tables: list[TableRef] = field(default_factory=list)
    where_clause: str = ''
    where_columns: list[str] = field(default_factory=list)
    order_columns: list[str] = field(default_factory=list)
    group_columns: list[str] = field(default_factory=list)
    select_columns: list[str] = field(default_factory=list)
    join_columns: list[str] = field(default_factory=list)
    # 各子句的原文片段（含关键字），用于把执行计划某一步指回「你写的哪一段」
    clauses: dict[str, list[str]] = field(default_factory=dict)

    @property
    def schema(self) -> str:
        """SQL 里显式写了模式名时用它；没写就空着，由生成器用字典视图自动定位。"""
        return next((t.schema for t in self.tables if t.schema), '')

    def table_for(self, plan_table: str | None, dialect: str) -> str:
        """把执行计划里的表名与原始 SQL 对上；对不上时退回 SQL 里的第一张表。"""
        target = _ident(plan_table or '').lower()
        for t in self.tables:
            if t.name.lower() == target:
                return t.name
        return self.tables[0].name if self.tables else _ident(plan_table or '')

    def columns_for(self, dialect: str, *groups: str) -> list[str]:
        """按方言返回数据字典里实际存储的大小写（达梦/Oracle 大写，其余原样）。"""
        upper = dialect in ('dameng', 'oracle', 'oceanbase_oracle')
        out: list[str] = []
        for group in groups:
            for col in getattr(self, group, []):
                name = col.upper() if upper else col
                if name not in out:
                    out.append(name)
        return out

    def summary(self) -> str:
        """给界面与 AI 上下文看的一句话：说明排查 SQL 是依据哪些真实对象生成的。"""
        bits = []
        if self.tables:
            bits.append('表 ' + ', '.join(t.name for t in self.tables))
        for label, cols in (('条件列', self.where_columns), ('排序列', self.order_columns),
                            ('分组列', self.group_columns), ('连接列', self.join_columns)):
            if cols:
                bits.append(f'{label} ' + ', '.join(cols))
        if self.where_clause.strip():
            bits.append('WHERE 条件已按原文带入')
        return '；'.join(bits) or '（原始 SQL 里未识别到可用的表与列）'


# WHERE 里出现在比较符左侧的列：O.STATUS = 'PAID' / STATUS IN (...) / CREATED_AT >= ...
_WHERE_COL = re.compile(r'(?:\b[A-Za-z_][\w$#]*\s*\.\s*)?([A-Za-z_][\w$#]*)\s*(?:=|<>|!=|>=|<=|>|<|\bLIKE\b|\bIN\b|\bBETWEEN\b|\bIS\b)', re.I)
# 通用列名（ORDER BY / GROUP BY / SELECT 列表 / ON 条件）
_ANY_COL = re.compile(r'(?:\b[A-Za-z_][\w$#]*\s*\.\s*)?([A-Za-z_][\w$#]*)', re.I)


def parse_sql(sql: str) -> SqlFacts:
    """解析原始 SQL。解析不到就返回空结构，由调用方做保守兜底，绝不编造对象名。"""
    raw = (sql or '').strip()
    if not raw:
        return SqlFacts()
    masked = _mask(raw)
    facts = SqlFacts(original_sql=raw.rstrip(';'))
    # 先把整条语句切成一段段连续原文，后面「步骤 ↔ SQL 片段」的指向就靠它
    facts.clauses = extract_clauses(raw, masked)

    # 1) 表与别名：FROM / JOIN / UPDATE / INTO 后面直到逗号或关键字为止
    for match in re.finditer(r'\b(?:FROM|JOIN|UPDATE|INTO)\s+([^\s,();]+)', masked, re.I):
        token = match.group(1).strip('"`[] ')
        if not _IDENT.match(token.replace('.', '')):
            continue
        parts = token.split('.')
        name, schema = _ident(parts[-1]), _ident(parts[-2]) if len(parts) > 1 else ''
        if not name or any(t.name == name for t in facts.tables):
            continue
        tail = masked[match.end():match.end() + 40]
        alias_match = re.match(r'\s+(?:AS\s+)?([A-Za-z_][\w$#]*)', tail, re.I)
        alias = alias_match.group(1) if alias_match and alias_match.group(1).upper() not in _STOP_WORDS else ''
        facts.tables.append(TableRef(name=name, schema=schema, alias=alias))

    # 2) 各子句片段：在掩码文本上定位，用等长下标切原文，字符串内容得以保留
    def slice_of(pattern: str, stop: str) -> tuple[str, str]:
        m = re.search(pattern, masked, re.I | re.S)
        if not m:
            return '', ''
        rest = masked[m.end():]
        end = re.search(stop, rest, re.I)
        stop_at = end.start() if end else len(rest)
        return raw[m.end():m.end() + stop_at], masked[m.end():m.end() + stop_at]

    where_raw, where_mask = slice_of(r'\bWHERE\b',
        r'\b(?:GROUP\s+BY|ORDER\s+BY|HAVING|LIMIT|FETCH|UNION|FOR\s+UPDATE)\b|;')
    facts.where_clause = where_raw.strip()
    facts.where_columns = _columns(where_mask, _WHERE_COL)

    order_raw, order_mask = slice_of(r'\bORDER\s+BY\b', r'\b(?:LIMIT|FETCH|OFFSET|UNION|FOR\s+UPDATE)\b|;')
    facts.order_columns = [c for c in _columns(order_mask, _ANY_COL)
                           if c.upper() not in ('ASC', 'DESC', 'NULLS', 'FIRST', 'LAST', 'COLLATE')]

    group_raw, group_mask = slice_of(r'\bGROUP\s+BY\b', r'\b(?:ORDER\s+BY|HAVING|LIMIT|FETCH|UNION)\b|;')
    facts.group_columns = _columns(group_mask, _ANY_COL)

    select_raw, select_mask = slice_of(r'\bSELECT\b(?:[\s\S]*?)\bFROM\b', r'(?!)')
    # SELECT 列表单独取：只保留纯列名/alias.col，函数、* 与表达式一律忽略
    select_match = re.search(r'\bSELECT\b([\s\S]*?)\bFROM\b', masked, re.I)
    if select_match:
        for piece in select_match.group(1).split(','):
            piece = piece.strip()
            if _IDENT.match(piece.replace('.', '')) and '*' not in piece:
                name = _ident(piece)
                if name and name.upper() not in _STOP_WORDS and name not in facts.select_columns:
                    facts.select_columns.append(name)

    # JOIN ON 条件里的连接列
    for m in re.finditer(r'\bON\b([\s\S]*?)(?=\b(?:WHERE|JOIN|GROUP\s+BY|ORDER\s+BY|LEFT|RIGHT|INNER|FULL)\b|;|$)', masked, re.I):
        facts.join_columns = [c for c in _columns(m.group(1), _WHERE_COL)
                              if c not in facts.join_columns]
    return facts


def in_list(columns: list[str]) -> str:
    """把列名列表拼成 SQL 的 IN 列表；列名已在生成前做过合法性校验。"""
    if not columns:
        return "''"
    return ', '.join(f"'{c}'" for c in columns)


def has_bind_vars(where: str) -> bool:
    """WHERE 里带 ? / :name 绑定变量时，不能原样复用到取证查询。"""
    return bool(re.search(r'\?|:\b[A-Za-z_][\w$#]*', where))
