"""sql_engine：执行计划解析、体检结论与规则诊断的回归用例。"""
import unittest

from backend.schemas import PlanResult
from backend.sql_engine import (PlanParser, diagnose, fill_plain_explanations,
                                rule_report, walk)
from tests.fixtures import PLAN_TEXT, SQL


class TestDamengPlan(unittest.TestCase):
    def setUp(self):
        self.plan = fill_plain_explanations(PlanParser('dameng').parse(PLAN_TEXT, SQL))

    def test_parse_structure(self):
        self.assertIsInstance(self.plan, PlanResult)
        self.assertEqual(self.plan.dialect, 'dameng')
        self.assertEqual(self.plan.node_count, 6)
        nodes = list(walk(self.plan.root))
        self.assertEqual(len(nodes), 6)
        self.assertEqual(self.plan.root.operation, 'NSET2')
        self.assertIn('CSCN2', [n.operation for n in nodes])
        self.assertTrue(self.plan.critical_path)

    def test_every_step_has_verdict_and_plain_words(self):
        for node in walk(self.plan.root):
            self.assertIn(node.status, ('normal', 'attention', 'abnormal'))
            self.assertTrue(node.plain_explanation, f'{node.operation} 缺大白话说明')

    def test_diagnose_is_idempotent(self):
        first = diagnose(self.plan, SQL)
        statuses = {n.id: n.status for n in walk(self.plan.root)}
        second = diagnose(self.plan, SQL)
        self.assertEqual(len(first), len(second))
        self.assertEqual({i.issue_type for i in first}, {i.issue_type for i in second})
        self.assertEqual(statuses, {n.id: n.status for n in walk(self.plan.root)})

    def test_rule_report_uses_dba_order(self):
        report = rule_report(self.plan, diagnose(self.plan, SQL), SQL)
        self.assertIn('DBA 处理顺序（先不动 SQL）', report)
        self.assertIn('一句话结论', report)
        self.assertIn('CSCN2', report)

    def test_empty_plan_raises_value_error(self):
        with self.assertRaises(ValueError):
            PlanParser('dameng').parse('   ', SQL)

    def test_generic_fallback_never_crashes(self):
        # 无法识别的计划文本也要能解析成树，不能把页面打挂
        for dialect in ('mysql', 'postgresql', 'oracle', 'oceanbase_oracle'):
            with self.subTest(dialect=dialect):
                plan = PlanParser(dialect).parse('some unrecognized plan line\n  child line', SQL)
                self.assertGreaterEqual(plan.node_count, 1)


if __name__ == '__main__':
    unittest.main()
