"""dba_sql：按「原始 SQL + 执行计划异常点」现造针对性取证 SQL 的回归用例。

锁住用户明确提过的要求：
- 正常步不铺查询 SQL，只有异常/要留意步才给；
- 表名、条件列、WHERE 都依据原始语句自动填好，不留占位符、不给通用模板；
- 发给 AI 的上下文必须带上步骤 ↔ SQL 片段对照。
"""
import re
import unittest

from backend.dba_sql import (STEP_AI_TASK, build_ai_context, build_diagnostic_queries,
                             build_step_contexts)
from backend.sql_engine import PlanParser, diagnose, fill_plain_explanations, walk
from tests.fixtures import PLAN_TEXT, SQL

_PLACEHOLDER = re.compile(r'<[^>]+>|\{[^{}]+\}')


class TestStepContexts(unittest.TestCase):
    def setUp(self):
        self.plan = fill_plain_explanations(PlanParser('dameng').parse(PLAN_TEXT, SQL))
        self.issues = diagnose(self.plan, SQL)
        self.contexts = build_step_contexts(self.plan, self.issues, SQL, PLAN_TEXT)

    def test_covers_every_node(self):
        self.assertEqual(set(self.contexts), {n.id for n in walk(self.plan.root)})

    def test_normal_steps_have_no_queries(self):
        for node in walk(self.plan.root):
            ctx = self.contexts[node.id]
            self.assertEqual(ctx.status, node.status)
            if node.status == 'normal':
                self.assertEqual(ctx.queries, [], f'正常步 {node.operation} 不该铺查询 SQL')

    def test_abnormal_or_attention_steps_have_queries(self):
        with_queries = [c for c in self.contexts.values() if c.queries]
        self.assertTrue(with_queries, '至少要有一步给出针对性查询')
        for ctx in with_queries:
            self.assertIn(ctx.status, ('abnormal', 'attention'))

    def test_queries_are_filled_from_original_sql(self):
        all_sql = '\n'.join(q.sql for c in self.contexts.values() for q in c.queries)
        self.assertTrue(all_sql.strip())
        # 不留 <模式名> / {table} 之类占位符
        self.assertIsNone(_PLACEHOLDER.search(all_sql), f'排查 SQL 残留占位符: {_PLACEHOLDER.search(all_sql)}')
        # 表名与条件列按原始 SQL 自动填好
        self.assertIn('ORDERS', all_sql.upper())
        self.assertIn('STATUS', all_sql.upper())
        self.assertIn('PAID', all_sql.upper())

    def test_queries_have_target_and_how_to_read(self):
        for ctx in self.contexts.values():
            for q in ctx.queries:
                self.assertEqual(q.node_id, ctx.node_id)
                self.assertTrue(q.title)
                self.assertTrue(q.how_to_read, f'{q.title} 缺结果判读说明')

    def test_sql_links_are_real_substrings(self):
        for ctx in self.contexts.values():
            for link in ctx.sql_links:
                self.assertIn(link.text, SQL)
            if ctx.sql_links:
                self.assertIn('这一步对应原始 SQL 的哪几段', ctx.sql_link_text)
            self.assertEqual(ctx.original_sql.strip(), SQL.strip())
            self.assertEqual(ctx.plan_text.strip(), PLAN_TEXT.strip())
            self.assertIn('orders', ctx.sql_facts)
            self.assertIn('条件列', ctx.sql_facts)

    def test_ai_task_forbids_inventing_data(self):
        self.assertIn('不要编造', STEP_AI_TASK)
        self.assertIn('不需要改 SQL', STEP_AI_TASK)
        self.assertIn('重跑 EXPLAIN', STEP_AI_TASK)

    def test_ai_context_contains_step_sql_mapping(self):
        queries = build_diagnostic_queries(self.plan, self.issues, SQL)
        text = build_ai_context(self.plan, self.issues, SQL, queries, PLAN_TEXT)
        self.assertIn('每一步对应原始 SQL 的哪几段', text)
        self.assertIsNone(_PLACEHOLDER.search(text))

    def test_other_dialects_fallback(self):
        # 没有原始 SQL / 其他方言时也不能抛错或吐出占位符
        for dialect in ('mysql', 'postgresql', 'oracle'):
            with self.subTest(dialect=dialect):
                plan = fill_plain_explanations(PlanParser(dialect).parse(
                    'some unrecognized plan line\n  child line', ''))
                issues = diagnose(plan, '')
                queries = build_diagnostic_queries(plan, issues, '')
                for q in queries:
                    self.assertIsNone(_PLACEHOLDER.search(q.sql))


if __name__ == '__main__':
    unittest.main()
