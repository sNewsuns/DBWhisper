"""sql_link：执行计划步骤「指回原始 SQL 片段」的回归用例。

最关键的契约：link.text 必须是原始 SQL 的子串，前端才能直接 indexOf 高亮。
"""
import unittest

from backend.schemas import PlanNode
from backend.sql_facts import parse_sql
from backend.sql_link import format_sql_links, link_for_node
from tests.fixtures import SQL


class TestSqlLink(unittest.TestCase):
    def setUp(self):
        self.facts = parse_sql(SQL)

    def links(self, operation):
        return link_for_node(PlanNode(id='n1', operation=operation), self.facts, SQL)

    def test_all_links_are_substrings_and_bounded(self):
        for op in ('CSCN2', 'SLCT2', 'SORT3', 'PRJT2', 'TOPN2', 'NSET2',
                   'HASH2_INNER_JOIN', 'BLKUP2', 'SSEK2', 'UNKNOWN_OPERATION'):
            with self.subTest(op=op):
                links = self.links(op)
                self.assertTrue(1 <= len(links) <= 3)
                for link in links:
                    self.assertIn(link.text, SQL, f'{op} 指向的片段不在原始 SQL 中')
                    self.assertTrue(link.text.strip())

    def test_operator_maps_to_right_clause(self):
        # link.part 是给界面看的中文标签（如「FROM 表名」）
        parts = lambda op: {link.part for link in self.links(op)}
        self.assertIn('ORDER BY 排序', parts('SORT3'))
        self.assertIn('WHERE 过滤条件', parts('SLCT2'))
        self.assertIn('FROM 表名', parts('CSCN2'))
        self.assertIn('JOIN 关联表与关联条件', parts('HASH2_INNER_JOIN'))
        self.assertIn('SELECT 要查的列', parts('PRJT2'))

    def test_unknown_operator_has_fallback(self):
        links = self.links('SOME_NEW_DAMENG_OP')
        self.assertTrue(links)
        self.assertIn(links[0].text, SQL)

    def test_format_contains_chinese_label(self):
        text = format_sql_links(self.links('CSCN2'))
        self.assertTrue(text.strip())
        self.assertIn('这一步', text)
        self.assertIn('FROM', text.upper())

    def test_empty_sql_does_not_invent_text(self):
        # 没有原始 SQL 时不编造片段，界面会自动收起指向卡片
        links = link_for_node(PlanNode(id='n1', operation='CSCN2'), parse_sql(''), '')
        self.assertEqual(links, [])
        self.assertEqual(format_sql_links(links), '')


if __name__ == '__main__':
    unittest.main()
