import { useState } from 'react'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { AlertOctagon, AlertTriangle, Bot, Check, Clipboard, FileCode2, Info, Lightbulb, ListChecks, ShieldCheck, Sparkles } from 'lucide-react'
import type { AnalysisResult, Severity } from '../types'

const severityText: Record<Severity, string> = { critical: '严重', high: '高风险', medium: '需关注', low: '提示', info: '信息' }

export default function AnalysisPanel({ analysis, loading, onSelectNode }: { analysis: AnalysisResult | null; loading: boolean; onSelectNode: (id: string) => void }) {
  const [tab, setTab] = useState<'report' | 'issues'>('report')
  const [copied, setCopied] = useState(false)
  if (loading) return <div className="analysis-loading"><div className="ai-orbit"><Sparkles size={26} /></div><h3>AI 正在逐步读懂执行计划</h3><p>结合计划成本、关键路径与规则诊断生成优化报告…</p><p className="loading-wait">当前默认模型是推理模型时，报告约需 1～2 分钟，请稍候；若超时会自动回退到本地规则报告，不会一直空转。</p><div className="loading-lines"><i /><i /><i /></div></div>
  if (!analysis) return <div className="analysis-empty"><Bot size={38} /><h3>不只告诉你哪里慢，还会告诉你为什么</h3><p>点击「开始智能分析」，这里会给出风险清单、逐步解读与可执行的优化建议。</p><div className="analysis-promises"><span><ListChecks size={15} />问题定位</span><span><Lightbulb size={15} />优化建议</span><span><FileCode2 size={15} />改写 SQL</span></div></div>

  const copy = async () => {
    await navigator.clipboard.writeText(analysis.report)
    setCopied(true); setTimeout(() => setCopied(false), 1600)
  }
  const counts = (['critical', 'high', 'medium', 'low'] as Severity[]).map(level => ({ level, count: analysis.issues.filter(i => i.severity === level).length }))

  return (
    <div className="analysis-result">
      <div className="analysis-meta"><span><Sparkles size={14} />{analysis.model_name}</span><span>{analysis.rule_based ? '规则诊断' : 'AI + 规则诊断'}</span>{analysis.tokens_used ? <span>{analysis.tokens_used} tokens</span> : null}<button onClick={copy}>{copied ? <Check size={14} /> : <Clipboard size={14} />}{copied ? '已复制' : '复制报告'}</button></div>
      <div className="severity-summary">{counts.map(({ level, count }) => <button key={level} className={`severity-stat ${level} ${count ? 'has-issues' : ''}`} onClick={() => { setTab('issues'); const first = analysis.issues.find(i => i.severity === level && i.node_id); if (first?.node_id) onSelectNode(first.node_id) }}><span>{level === 'critical' ? <AlertOctagon size={17} /> : level === 'high' ? <AlertTriangle size={17} /> : level === 'medium' ? <Info size={17} /> : <ShieldCheck size={17} />}</span><strong>{count}</strong><small>{severityText[level]}</small></button>)}</div>
      <div className="analysis-tabs"><button className={tab === 'report' ? 'active' : ''} onClick={() => setTab('report')}><Sparkles size={14} />智能分析报告</button><button className={tab === 'issues' ? 'active' : ''} onClick={() => setTab('issues')}><ListChecks size={14} />问题清单 <span>{analysis.issues.length}</span></button></div>
      {tab === 'report' ? <div className="report-content">
        <div className="markdown-body"><ReactMarkdown remarkPlugins={[remarkGfm]}>{analysis.report}</ReactMarkdown></div>
        {analysis.optimized_sql && <div className="optimized-sql"><div><FileCode2 size={15} /><strong>备选：SQL 改写（最后一招）</strong><button onClick={() => navigator.clipboard.writeText(analysis.optimized_sql || '')}><Clipboard size={13} />复制</button></div><pre>{analysis.optimized_sql}</pre></div>}
      </div> : <div className="issue-list">{analysis.issues.length === 0 ? <div className="no-issues"><Check size={26} /><h4>未发现明显规则风险</h4><p>仍建议结合实际数据量、索引和业务耗时判断。</p></div> : analysis.issues.map(issue => <article className={`issue-card ${issue.severity}`} key={issue.id} onClick={() => issue.node_id && onSelectNode(issue.node_id)}><div className="issue-card-top"><span className={`severity-badge ${issue.severity}`}>{severityText[issue.severity]}</span><code>{issue.issue_type}</code>{issue.node_id && <button>定位步骤 ↗</button>}</div><h4>{issue.title}</h4><p>{issue.description}</p><ul>{issue.suggestions.map((suggestion, i) => <li key={i}><Lightbulb size={13} />{suggestion}</li>)}</ul></article>)}</div>}
      {analysis.web_sources.length > 0 && <div className="web-sources"><h4>联网参考资料</h4>{analysis.web_sources.map((source, i) => <a key={i} href={source.url} target="_blank" rel="noreferrer">{source.title}<span>↗</span></a>)}</div>}
      <div className="analysis-disclaimer">AI 建议需结合真实数据量与业务约束验证；索引或 SQL 变更请先在测试环境执行。</div>
    </div>
  )
}
