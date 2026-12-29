import { useEffect, useMemo, useState } from 'react'
import type { ReactNode } from 'react'
import { AlertTriangle, ArrowDown, Check, CheckCircle2, ChevronDown, ChevronRight, CircleAlert, Clipboard, Clock3, FlaskConical, GitBranch, Lightbulb, Link2, ListTree, Route, Rows3, Send, ShieldAlert, ShieldCheck, Table2, Zap } from 'lucide-react'
import type { AnalysisResult, PlanNode, PlanResult, SqlLink, StepContext } from '../types'

const operationNames: Record<string, string> = {
  TABLE_ACCESS_FULL: '全表扫描', TABLE_FULL_SCAN: '全表扫描', TABLE_SCAN: '表扫描', TABLE_GET: '主键单行读取',
  TABLE_RANGE_GET: '主键范围读取', NESTED_LOOP_JOIN: '嵌套循环连接', HASH_JOIN: '哈希连接',
  MERGE_JOIN: '归并连接', SORT: '排序', SORT_MERGE_JOIN: '排序归并连接', TEMP_TABLE: '临时表',
  MATERIALIZED_VIEW: '物化视图', AGGREGATE: '聚合计算', LIMIT: '限制返回行数', PROJECTION: '字段投影',
  FILTER: '条件过滤', EXCHANGE: '并行数据交换', PX_COORDINATOR: '并行协调', DISTRIBUTED: '分布式执行',
}

function opName(operation: string) {
  const normalized = operation.toUpperCase().replace(/ /g, '_')
  if (operationNames[normalized]) return operationNames[normalized]
  for (const [key, value] of Object.entries(operationNames)) if (normalized.includes(key)) return value
  return '执行算子'
}

// 给看不懂执行计划的人用：每步直接给正常 / 要留意 / 异常的结论
// localStorage 里可能存着改版前的旧计划（没有 status），按严重程度兜底
export const statusLabel = { normal: '正常', attention: '要留意', abnormal: '异常' }
export type StepStatus = keyof typeof statusLabel
export function statusOf(node: PlanNode): StepStatus {
  if (node.status) return node.status
  if (node.severity === 'critical' || node.severity === 'high') return 'abnormal'
  if (node.severity === 'medium' || node.severity === 'low') return 'attention'
  return 'normal'
}

export default function PlanGraph({ plan, analysis, selectedId, onSelect, stepContexts }: { plan: PlanResult | null; analysis: AnalysisResult | null; selectedId: string | null; onSelect: (id: string) => void; stepContexts?: Record<string, StepContext> }) {
  const [collapsed, setCollapsed] = useState<Set<string>>(new Set())
  const selected = useMemo(() => {
    if (!plan || !selectedId) return null
    const walk = (node: PlanNode): PlanNode | null => {
      if (node.id === selectedId) return node
      for (const child of node.children) { const result = walk(child); if (result) return result }
      return null
    }
    return walk(plan.root)
  }, [plan, selectedId])

  if (!plan) return <div className="plan-empty"><ListTree size={34} /><h3>执行计划将在这里变成流程图</h3><p>解析后，点每一步就能看到它在干什么，用大白话讲，不讲术语。</p><div className="mini-flow"><span>读数据</span><ArrowDown size={14} /><span>挑一挑 / 拼一拼</span><ArrowDown size={14} /><span>给结果</span></div></div>

  const toggle = (id: string) => setCollapsed(prev => { const next = new Set(prev); if (next.has(id)) next.delete(id); else next.add(id); return next })
  const selectedIssues = analysis?.issues.filter(issue => issue.node_id === selected?.id) || []

  return (
    <div className="plan-graph">
      <div className="plan-summary-bar">
        <div><ListTree size={15} /><strong>{plan.node_count}</strong><span>个步骤</span></div>
        {plan.total_cost != null && <div><Zap size={15} /><span>成本</span><strong>{plan.total_cost.toLocaleString()}</strong></div>}
        {plan.total_time_ms != null && <div><Clock3 size={15} /><span>耗时</span><strong>{plan.total_time_ms.toFixed(2)} ms</strong></div>}
        <div className="plan-tree-actions"><button onClick={() => setCollapsed(new Set())}>全部展开</button><button onClick={() => setCollapsed(new Set([plan.root.id]))}>收起分支</button></div>
      </div>
      <div className="critical-legend"><Route size={13} /><span>紫色框连起来的那条线，就是最该先看的一条路</span></div>
      <div className="plan-tree-wrap">
        <TreeNode node={plan.root} selectedId={selectedId} onSelect={onSelect} collapsed={collapsed} toggle={toggle} />
      </div>
      {selected && <div className="node-detail">
        <div className="node-detail-head"><div><span className={`severity-dot ${selected.severity}`} /><strong>{selected.operation}</strong><span>{opName(selected.operation)}</span></div><span className={`status-badge ${statusOf(selected)}`}>{statusLabel[statusOf(selected)]}</span></div>
        <div className="plain-explain">
          <span className="plain-label">这一步的结论</span>
          <p>{selected.plain_explanation || selected.explanation || '这一步是数据库干活的一个环节。'}</p>
          {selected.plain_reason && <p className="plain-reason"><b>为什么</b>{selected.plain_reason}</p>}
          {selected.plain_fix && <p className="plain-fix"><b>DBA 怎么做（先不动 SQL）</b>{selected.plain_fix}</p>}
        </div>
        {/* 关联原始 SQL：不管正常还是异常，都指出这一步在干用户写的哪一段 */}
        <SqlLinkCard context={stepContexts?.[selected.id]} />
        {/* 正常步骤只给说明和指向，不铺查询语句；要留意 / 异常才展开针对性查询 SQL */}
        {statusOf(selected) === 'normal'
          ? <div className="step-normal-hint"><CheckCircle2 size={13} />这一步判定正常，不用去库里查；看上面标出的原始 SQL 部分就行。</div>
          : <StepQueryList context={stepContexts?.[selected.id]} />}
        <details className="node-more"><summary>看专业解释与具体数字</summary><p className="node-explanation">{selected.explanation || '这个步骤是执行计划中的一个处理算子。'}</p></details>
        <div className="node-facts">
          {selected.table && <span><Table2 size={13} />{selected.table}{selected.alias ? ` (${selected.alias})` : ''}</span>}
          {selected.access_type && <span><GitBranch size={13} />{selected.access_type}</span>}
          {selected.rows != null && <span><Rows3 size={13} />预估 {selected.rows.toLocaleString()} 行</span>}
          {selected.actual_rows != null && <span><Rows3 size={13} />实际 {selected.actual_rows.toLocaleString()} 行</span>}
          {selected.cost != null && <span><Zap size={13} />成本 {selected.cost_display || selected.cost}</span>}
          {selected.time_ms != null && <span><Clock3 size={13} />{selected.time_ms.toFixed(2)} ms</span>}
        </div>
        {selected.warnings?.map((text, i) => <div className="node-advice warning" key={`w${i}`}><AlertTriangle size={14} /><span>{text}</span></div>)}
        {selected.suggestions?.map((text, i) => <div className="node-advice" key={`s${i}`}><Lightbulb size={14} /><span>{text}</span></div>)}
        {selectedIssues.map(issue => <div className={`node-issue ${issue.severity}`} key={issue.id}><CircleAlert size={15} /><div><strong>{issue.title}</strong><p>{issue.description}</p><ul>{issue.suggestions.map((s, i) => <li key={i}>{s}</li>)}</ul></div></div>)}
        {selected.key && <details className="node-more"><summary>查看索引与过滤条件</summary><dl>{selected.key && <><dt>使用索引</dt><dd>{selected.key}</dd></>}{selected.possible_keys?.length ? <><dt>候选索引</dt><dd>{selected.possible_keys.join(', ')}</dd></> : null}{selected.filter && <><dt>过滤条件</dt><dd>{selected.filter}</dd></>}{selected.access_predicate && <><dt>访问条件</dt><dd>{selected.access_predicate}</dd></>}</dl></details>}
      </div>}
    </div>
  )
}

function TreeNode({ node, selectedId, onSelect, collapsed, toggle }: { node: PlanNode; selectedId: string | null; onSelect: (id: string) => void; collapsed: Set<string>; toggle: (id: string) => void }) {
  const isCollapsed = collapsed.has(node.id)
  const hasChildren = node.children.length > 0
  return (
    <div className={`tree-node depth-${Math.min(node.depth, 6)}`}>
      <div className={`plan-node ${node.severity} ${node.critical_path ? 'critical-path' : ''} ${selectedId === node.id ? 'selected' : ''}`}>
        {hasChildren && <button className="node-collapse" onClick={() => toggle(node.id)} aria-label={isCollapsed ? '展开' : '收起'}>{isCollapsed ? <ChevronRight size={14} /> : <ChevronDown size={14} />}</button>}
        <button className="node-main" onClick={() => onSelect(node.id)}>
          <span className="node-step">{node.depth + 1}</span>
          <span className="node-operation"><code>{node.operation}</code><small>{opName(node.operation)}</small></span>
          {node.table && <span className="node-table"><Table2 size={12} />{node.table}</span>}
          <span className="node-metrics">{node.rows != null && <span><Rows3 size={12} />{formatNumber(node.rows)} 行</span>}{node.cost != null && <span><Zap size={12} />{node.cost_display || formatNumber(node.cost)}</span>}{node.time_ms != null && <span><Clock3 size={12} />{node.time_ms.toFixed(1)}ms</span>}</span>
          <span className={`node-severity status-${statusOf(node)}`}>{statusOf(node) === 'normal' ? <CheckCircle2 size={14} /> : statusOf(node) === 'attention' ? <ShieldAlert size={14} /> : <AlertTriangle size={14} />}{statusLabel[statusOf(node)]}</span>
        </button>
      </div>
      {hasChildren && !isCollapsed && <div className="tree-children">{node.children.map(child => <TreeNode key={child.id} node={child} selectedId={selectedId} onSelect={onSelect} collapsed={collapsed} toggle={toggle} />)}</div>}
      {hasChildren && isCollapsed && <button className="collapsed-count" onClick={() => toggle(node.id)}>+ {countNodes(node) - 1} 个子步骤</button>}
    </div>
  )
}

/** 旧版本地缓存里的 stepContext 可能没有 task_prompt，给一份兜底口径。 */
const FALLBACK_TASK = '你是资深 DBA，请结合原始 SQL、执行计划原文、这一步的判定和我实际查到的结果，给出调优方向。优先给不需要改 SQL 的数据库侧动作（补索引 → 更新统计信息 → 调内存参数 → 核对表结构），SQL 改写只作最后一招；不要编造耗时、行数或查询结果里没有的信息，证据不足就明说需要补查什么。'

/** 把「用户实际查回来的结果」拼进上下文，生成可直接发给旁边 AI 的一条消息。
 *  关键是三样东西都在：原始 SQL、执行计划原文、查询结果；任务口径只要求 AI 回复调优方向。 */
function buildAiMessage(context: StepContext, results: Record<string, string>): string {
  const diagnose = context.queries.filter(q => q.phase !== 'verify')
  const verify = context.queries.filter(q => q.phase === 'verify')
  const lines: string[] = [
    `# 请分析执行计划的「${context.step_title || context.operation}」，给出调优方向`, '',
    '> 下面已给齐原始 SQL、执行计划原文、这一步的判定和我实际查到的结果，请直接据此分析，不要再索要环境信息。', '',
    '## 0. 任务说明', '', context.task_prompt || FALLBACK_TASK, '',
    '## 1. 原始 SQL', '', '```sql', context.original_sql || '（未提供原始 SQL）', '```', '',
    `> 从原始 SQL 识别到：${context.sql_facts || '（未识别到可用的表与列）'}`, '',
    '## 2. 执行计划原文', '', `> 数据库方言：${context.dialect_name || ''}`, '',
    '```text', context.plan_text || '（未提供计划原文）', '```', '',
    '## 3. 这一步的判定与异常点', '', context.step_summary || '', '',
  ]
  // 与界面高亮的是同一份「对应原始 SQL 哪几段」说明，后端消息里也用的这一段
  if (context.sql_link_text) lines.push(context.sql_link_text, '')
  for (const point of context.abnormal_points || []) lines.push(`- 异常点：${point}`, '')
  lines.push('## 4. 针对异常点跑的排查 SQL 与结果', '',
    '> 以下 SQL 已按原始 SQL 的真实表名、条件列与 WHERE 条件生成，可直接执行，无需替换占位符。', '')
  for (const q of diagnose) {
    lines.push(`### ${q.id}. ${q.category === 'action' ? '【需 DBA 确认后执行】' : '【只读排查】'}${q.title}`, '',
      `- 为什么查：${q.purpose}`, '', '```sql', q.sql, '```', '', `- 结果怎么看：${q.how_to_read}`)
    if (q.caution) lines.push(`- 注意：${q.caution}`)
    lines.push('', '实际查询结果：', '```text', (results[q.id] || '').trim() || '未执行', '```', '')
  }
  if (verify.length) {
    lines.push('## 5. 改完后的验证步骤', '')
    for (const q of verify) lines.push(`### ${q.id}. ${q.title}`, '', '```sql', q.sql, '```', '', `- ${q.how_to_read}`, '')
  }
  lines.push('## 6. 请开始回复调优方向', '', '（请严格按第 0 节的要求回答。）', '')
  return lines.join('\n')
}

/** 把这一步对应的几段原文，在完整原始 SQL 里标出来（区间合并，避免重叠嵌套）。 */
function highlightSql(sql: string, links: SqlLink[]): ReactNode[] {
  const ranges: [number, number][] = []
  for (const link of links) {
    if (!link.text) continue
    const start = sql.indexOf(link.text)
    if (start >= 0) ranges.push([start, start + link.text.length])
  }
  ranges.sort((a, b) => a[0] - b[0])
  const merged: [number, number][] = []
  for (const [start, end] of ranges) {
    const last = merged[merged.length - 1]
    if (last && start <= last[1]) last[1] = Math.max(last[1], end)
    else merged.push([start, end])
  }
  if (!merged.length) return [sql]
  const parts: ReactNode[] = []
  let cursor = 0
  merged.forEach(([start, end], index) => {
    if (start > cursor) parts.push(sql.slice(cursor, start))
    parts.push(<mark className="sql-hl" key={`hl${index}`}>{sql.slice(start, end)}</mark>)
    cursor = end
  })
  if (cursor < sql.length) parts.push(sql.slice(cursor))
  return parts
}

/** 指向原始 SQL：让看不懂计划的人也能对上「计划里这一步，干的是我写的哪句话」。
 *  正常步骤只靠这一块 + 上面的结论说明；异常步骤下面再补针对性查询 SQL。 */
function SqlLinkCard({ context }: { context?: StepContext }) {
  const sql = context?.original_sql || ''
  const links = context?.sql_links || []
  if (!sql) return null
  return <div className="sql-link-card">
    <div className="sql-link-head"><Link2 size={14} /><strong>这一步对应原始 SQL 的哪一段</strong>
      <span>{links.length ? `标出 ${links.length} 处` : '整条语句'}</span></div>
    <pre className="sql-link-code">{highlightSql(sql, links)}</pre>
    {!!links.length && <div className="sql-link-notes">
      {links.map((link, index) => <p key={index}><b>{link.part}</b>{link.note}</p>)}
    </div>}
    <p className="sql-link-tip">黄底标出的那几段，就是计划里这一步正在干的活。</p>
  </div>
}

/** 点开异常 / 要留意的步骤后，在「结论 + 原始 SQL 指向」下面补上该查的 SQL。
 *  流程：复制 SQL 去库里跑 → 把结果贴回对应卡片 → 一键复制完整消息发给 AI 回调优方向。 */
function StepQueryList({ context }: { context?: StepContext }) {
  const [copied, setCopied] = useState('')
  const [results, setResults] = useState<Record<string, string>>({})
  const nodeId = context?.node_id || ''
  // 结果按步骤存本地，切页面再回来也不丢
  useEffect(() => {
    try { setResults(JSON.parse(localStorage.getItem(`dbwhisper.step-results.${nodeId}`) || '{}')) }
    catch { setResults({}) }
  }, [nodeId])
  const saveResult = (id: string, text: string) => setResults(prev => {
    const next = { ...prev, [id]: text }
    try { localStorage.setItem(`dbwhisper.step-results.${nodeId}`, JSON.stringify(next)) } catch { /* 本地存储不可用则仅本次会话保留 */ }
    return next
  })
  const copy = async (text: string, key: string) => {
    try { await navigator.clipboard.writeText(text) } catch { return }
    setCopied(key); setTimeout(() => setCopied(''), 1600)
  }
  if (!context) return <div className="step-queries-empty">解析计划后，这里会在结论下面补上这一步该查的 SQL。</div>
  const diagnose = context.queries.filter(q => q.phase !== 'verify')
  const verify = context.queries.filter(q => q.phase === 'verify')
  const filled = diagnose.filter(q => (results[q.id] || '').trim()).length
  return <div className="step-queries-wrap">
    <div className="step-queries-head">
      <div><strong><FlaskConical size={14} />说明补充：针对异常点的查询</strong><small>先判定异常 → 拿按原始 SQL 填好的查询去库里实查 → 结果贴回 → 一键复制发给 AI 回调优方向</small></div>
      <button className="copy-ai" onClick={() => copy(buildAiMessage(context, results), 'ai')}>{copied === 'ai' ? <Check size={13} /> : <Send size={13} />}{copied === 'ai' ? '已复制' : '复制给 AI（含原始 SQL 和计划）'}</button>
    </div>
    {(context.abnormal_points?.length || context.sql_facts) && <div className="step-evidence-intro">
      {!!context.abnormal_points?.length && <p className="step-points"><b>先判断的异常点</b><span>{context.abnormal_points.map((p, i) => <em key={i}>{i + 1}. {p}</em>)}</span></p>}
      {context.sql_facts && <p className="step-facts"><b>已从原始 SQL 识别</b>{context.sql_facts}。下面的查询已用这些真实表名、列名和 WHERE 条件填好，不需要补占位符。</p>}
    </div>}
    <div className="step-queries-actions">
      <button onClick={() => copy(diagnose.map(q => `-- ${q.id} ${q.title}\n${q.sql}`).join('\n\n'), 'all')}>{copied === 'all' ? <Check size={12} /> : <Clipboard size={12} />}{copied === 'all' ? '已复制' : '复制全部查询 SQL'}</button>
      <span>已贴回结果 {filled}/{diagnose.length} 条{filled ? '，复制给 AI 会带上' : '（没跑的会标「未执行」）'}</span>
    </div>
    <details className="step-queries-details" open>
      <summary>共 {diagnose.length} 条查询、{verify.length} 条改完验证，点此收起 / 展开</summary>
      <div className="step-query-list">
        {diagnose.map(q => <StepQueryCard key={q.id} query={q} copied={copied} onCopy={copy} result={results[q.id] || ''} onResult={saveResult} />)}
      </div>
      <div className="step-verify-head"><FlaskConical size={13} /><strong>改完怎么在库里验证</strong><span>跑完把输出贴回工具重新解析，对比异常步数</span></div>
      <div className="step-query-list">
        {verify.map(q => <StepQueryCard key={q.id} query={q} copied={copied} onCopy={copy} result="" onResult={saveResult} />)}
      </div>
    </details>
  </div>
}

function StepQueryCard({ query, copied, onCopy, result, onResult }: {
  query: import('../types').DiagnosticQuery; copied: string
  onCopy: (text: string, key: string) => void; result: string; onResult: (id: string, text: string) => void
}) {
  const isVerify = query.phase === 'verify'
  const isAction = query.category === 'action'
  return <article className={`step-query-card ${isVerify ? 'is-verify' : ''} ${isAction ? 'is-action' : ''}`}>
    <div className="step-query-top">
      <span className="step-query-id">{query.id}</span><strong>{query.title}</strong>
      <span className={`step-query-tag ${isVerify ? 'verify' : isAction ? 'action' : 'readonly'}`}>
        {isVerify ? <FlaskConical size={11} /> : isAction ? <AlertTriangle size={11} /> : <ShieldCheck size={11} />}
        {isVerify ? '改完验证' : isAction ? '需确认后执行' : '排查取证'}</span>
      <button onClick={() => onCopy(query.sql, query.id)} title="复制这条 SQL">{copied === query.id ? <Check size={13} /> : <Clipboard size={13} />}</button>
    </div>
    {query.target && <p className="step-query-target"><b>针对</b>{query.target}</p>}
    <p className="step-query-purpose">{query.purpose}</p>
    <pre className="step-query-sql">{query.sql}</pre>
    <p className="step-query-read"><b>结果怎么看</b>{query.how_to_read}</p>
    {query.caution && <p className="step-query-caution"><AlertTriangle size={12} />{query.caution}</p>}
    {!isVerify && <div className="step-result-box">
      <label>把 {query.id} 在数据库里查出来的结果原样贴这里</label>
      <textarea rows={3} value={result} onChange={e => onResult(query.id, e.target.value)} placeholder={'例如：\nOWNER   TABLE_NAME  NUM_ROWS  LAST_ANALYZED\nSYSDBA  ORDERS      986420   2026-12-01'} />
      {result.trim() && <span className="step-result-ok"><Check size={11} />已贴回，复制给 AI 时会带上</span>}
    </div>}
  </article>
}

function countNodes(node: PlanNode): number { return 1 + node.children.reduce((sum, child) => sum + countNodes(child), 0) }
function formatNumber(value: number) { return value >= 1000000 ? `${(value / 1000000).toFixed(1)}M` : value >= 1000 ? `${(value / 1000).toFixed(1)}K` : value.toLocaleString() }
