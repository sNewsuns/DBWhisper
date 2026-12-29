"""sql_facts：原始 SQL 结构化提取的回归用例。

重点锁住踩过的坑：LEFT JOIN 被切进 FROM 段、字符串字面量污染列名、
以及排查 SQL 里残留占位符。
"""
import unittest

from backend.sql_facts import has_bind_vars, in_list, parse_sql
from tests.fixtures import SQL


class TestParseSql(unittest.TestCase):
    def setUp(self):
        self.facts = parse_sql(SQL)

    def test_tables_and_aliases(self):
        names = [t.name for t in self.facts.tables]
        self.assertIn('orders', names)
        self.assertIn('customers', names)
        aliases = {t.name: t.alias for t in self.facts.tables}
        self.assertEqual(aliases.get('orders'), 'o')
        self.assertEqual(aliases.get('customers'), 'c')

    def test_where_keeps_literal_and_extracts_columns(self):
        self.assertIn("o.status = 'PAID'", self.facts.where_clause)
        self.assertIn('status', self.facts.where_columns)
        self.assertIn('created_at', self.facts.where_columns)
        # 字符串字面量里的词不能被当成列名
        self.assertNotIn('PAID', self.facts.where_columns)
        self.assertNotIn('2026', self.facts.where_columns)

    def test_order_join_columns(self):
        self.assertIn('created_at', self.facts.order_columns)
        self.assertNotIn('DESC', [c.upper() for c in self.facts.order_columns])
        self.assertIn('customer_id', self.facts.join_columns)

    def test_clause_split_keeps_left_join_out_of_from(self):
        # 回归：早期 LEFT 修饰词被切进 FROM 段，导致高亮错位
        clauses = self.facts.clauses
        for name in ('SELECT', 'FROM', 'JOIN', 'WHERE', 'ORDER BY', 'LIMIT'):
            self.assertIn(name, clauses, f'缺少子句 {name}')
        from_text = ' '.join(clauses['FROM'])
        self.assertNotIn('LEFT', from_text.upper())
        self.assertTrue(' '.join(clauses['JOIN']).upper().lstrip().startswith('LEFT JOIN'))
        # 每段都必须是原文子串，否则前端无法 indexOf 高亮
        for parts in clauses.values():
            for part in parts:
                self.assertIn(part, SQL)

    def test_empty_sql_is_safe(self):
        empty = parse_sql('')
        self.assertEqual(empty.tables, [])
        self.assertIsInstance(empty.summary(), str)
        self.assertEqual(empty.clauses, {})

    def test_bind_vars_and_in_list(self):
        self.assertTrue(has_bind_vars('status = :st AND id = ?'))
        self.assertFalse(has_bind_vars("status = 'PAID'"))
        self.assertEqual(in_list([]), "''")
        self.assertEqual(in_list(['STATUS', 'CREATED_AT']), "'STATUS', 'CREATED_AT'")

    def test_group_by_and_schema(self):
        facts = parse_sql('SELECT dept, COUNT(*) FROM sys.emp WHERE sal > 100 GROUP BY dept ORDER BY dept;')
        self.assertIn('dept', facts.group_columns)
        self.assertEqual(facts.schema, 'sys')
        self.assertEqual([t.name for t in facts.tables], ['emp'])


if __name__ == '__main__':
    unittest.main()
