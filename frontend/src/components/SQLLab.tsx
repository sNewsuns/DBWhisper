import { useEffect, useMemo, useRef, useState } from 'react'
import { AlertCircle, Braces, ChevronDown, Database, FileInput, FileUp, Link2, LoaderCircle, RotateCcw, ScanSearch, Settings2, Sparkles, WandSparkles } from 'lucide-react'
import { api, defaultModel } from '../api'
import type { AnalysisResponse, DbaContext, Dialect, PlanNode, PlanResult, Settings, SqlConnection } from '../types'
import PlanGraph, { statusLabel, statusOf } from './PlanGraph'
import AnalysisPanel from './AnalysisPanel'

const samples: Record<string, { sql: string; plan: string }> = {
  mysql: {
    sql: `SELECT o.order_id, c.customer_name, o.total_amount, o.created_at\nFROM orders o\nLEFT JOIN customers c ON c.customer_id = o.customer_id\nWHERE o.status = 'PAID'\n  AND o.created_at >= '2026-01-01'\nORDER BY o.created_at DESC\nLIMIT 20;`,
    plan: `id\tselect_type\ttable\ttype\tpossible_keys\tkey\trows\tfiltered\tExtra\n1\tSIMPLE\to\tALL\tidx_status\tNULL\t986420\t10.00\tUsing where; Using filesort\n1\tSIMPLE\tc\teq_ref\tPRIMARY\tPRIMARY\t1\t100.00\tNULL`,
  },
  oceanbase_mysql: {
    sql: `SELECT /*+ NO_USE_HASH */ o.order_id, o.total_amount\nFROM orders o\nWHERE o.status = 'PAID'\nORDER BY o.created_at DESC\nLIMIT 100;`,
    plan: `|ID|OPERATOR             |NAME  |EST. ROWS|COST  |\n-----------------------------------------------\n|0 |LIMIT                |      |100      |486220|\n|1 | TOP-N SORT          |      |100      |486219|\n|2 |  TABLE FULL SCAN    |orders|1000000  |385421|`,
  },
  oracle: {
    sql: `SELECT * FROM orders o WHERE o.status = 'PAID' ORDER BY o.created_at DESC;`,
    plan: `--------------------------------------------------------------------\n| Id | Operation         | Name   | Rows  | Cost (%CPU) | Time     |\n--------------------------------------------------------------------\n|  0 | SELECT STATEMENT  |        | 10000 |  9200  (1)  | 00:00:01 |\n|  1 |  SORT ORDER BY    |        | 10000 |  9200  (1)  | 00:00:01 |\n|* 2 |   TABLE ACCESS FULL| ORDERS| 10000 |  9100  (1)  | 00:00:01 |\n--------------------------------------------------------------------`,
  },
  dameng: {
    sql: `SELECT o.order_id, o.total_amount, o.created_at\nFROM orders o\nWHERE o.status = 'PAID'\nORDER BY o.created_at DESC\nLIMIT 100;`,
    plan: `1   #NSET2: [20, 100, 148]\n2     #PRJT2: [20, 100, 148]; exp_num(3), is_atom(FALSE)\n3       #TOPN2: [20, 100, 148]; top_num(100)\n4         #SORT3: [20, 100000, 148]; key_num(1), split_flag(1)\n5           #SLCT2: [20, 100000, 148]; ORDERS.STATUS = 'PAID'; slct_pushdown(0)\n6             #CSCN2: [12, 986420, 96]; INDEX33555476(ORDERS as O); btr_scan(1); need_slct(0)\n\nPredicate Information (identified by operation id):\n---------------------------------------------------\n5 - filter(O.STATUS = 'PAID')`,
  },
}

const defaultPort = (dialect: Dialect) => dialect === 'dameng' ? 5236 : dialect === 'postgresql' ? 5432 : dialect === 'oracle' || dialect === 'oceanbase_oracle' ? 1521 : 3306

// 工作台状态存浏览器本地：切换左侧页面时组件会被卸载，有了它回来内容还在，刷新页面也不丢。
// 连接信息（含密码）故意不存，符合「连接信息不会被保存」的原有约定。
const STORAGE_KEY = 'dbwhisper.sql-lab.v1'
type SavedLab = {
  dialect?: Dialect; mode?: 'text' | 'auto'; sql?: string; planText?: string
  plan?: PlanResult | null; result?: AnalysisResponse | null; selectedId?: string | null
  model?: string; detail?: string; webSearch?: boolean; configOpen?: boolean
  dbaContext?: DbaContext | null
}
function loadSaved(): SavedLab {
  try { return JSON.parse(localStorage.getItem(STORAGE_KEY) || '{}') as SavedLab } catch { return {} }
}

export default function SQLLab({ settings }: { settings: Settings }) {
  const saved = useMemo(loadSaved, [])
  const initialDialect: Dialect = saved.dialect || 'dameng'
  const [dialect, setDialect] = useState<Dialect>(initialDialect)
  const [mode, setMode] = useState<'text' | 'auto'>(saved.mode || 'text')
  const [sql, setSql] = useState(saved.sql || '')
  const [planText, setPlanText] = useState(saved.planText || '')
  const [plan, setPlan] = useState<PlanResult | null>(saved.plan || null)
  const [result, setResult] = useState<AnalysisResponse | null>(saved.result || null)
  // 步骤级上下文：点开某一步时给出查询 SQL 与交给 AI 的背景，仅解析时由独立接口生成
  const [dbaContext, setDbaContext] = useState<DbaContext | null>(saved.dbaContext || null)
  const [selectedId, setSelectedId] = useState<string | null>(saved.selectedId ?? null)
  const [loading, setLoading] = useState(false)
  const [parsing, setParsing] = useState(false)
  const [error, setError] = useState('')
  const [configOpen, setConfigOpen] = useState(saved.configOpen ?? true)
  const [model, setModel] = useState(saved.model || settings.default_model)
  // 默认用最简洁的说明；想看更细的仍可在「分析配置」里切换
  const [detail, setDetail] = useState(saved.detail || '简洁')
  const [webSearch, setWebSearch] = useState(saved.webSearch || false)
  const [connection, setConnection] = useState<SqlConnection>({ host: '127.0.0.1', port: defaultPort(initialDialect), username: '', password: '', database: '' })
  const planFileRef = useRef<HTMLInputElement>(null)

  // 任一字段变化就写回本地；浏览器存储满时静默忽略，不影响正常使用
  useEffect(() => {
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify({
        dialect, mode, sql, planText, plan, result, selectedId, model, detail, webSearch, configOpen, dbaContext,
      }))
    } catch { /* 本地存储不可用时仅退化为不保留 */ }
  }, [dialect, mode, sql, planText, plan, result, selectedId, model, detail, webSearch, configOpen, dbaContext])

  const updateConnection = (key: keyof SqlConnection, value: string | number) => setConnection(prev => ({ ...prev, [key]: value }))
  const selectResult = (response: AnalysisResponse) => {
    setResult(response); setPlan(response.plan || null)
    // 分析结果里带的步骤上下文与独立接口同源，无需再请求一次
    if (response.analysis.diagnostic_queries && response.analysis.ai_context) {
      setDbaContext({ dialect: response.plan?.dialect || dialect, queries: response.analysis.diagnostic_queries,
        ai_context: response.analysis.ai_context, step_contexts: response.analysis.step_contexts || {} })
    }
    const first = response.analysis.issues.find(i => i.severity === 'critical' && i.node_id) || response.analysis.issues.find(i => i.node_id)
    setSelectedId(first?.node_id || response.plan?.root.id || null)
  }

  // 仅解析计划的场景：纯本地规则生成每一步的查询 SQL 与上下文，不经过大模型，速度快
  const fetchDbaContext = async (planData: PlanResult) => {
    try {
      const response = await api<DbaContext>('/api/sql/dba-context', { method: 'POST', body: JSON.stringify({ dialect, sql, plan_text: planText, plan_data: planData }) })
      setDbaContext(response)
    } catch { setDbaContext(null) }
  }

  // 本地缓存里可能存着改版前的步骤上下文（没有「对应原始 SQL 哪一段」的指向）。
  // 检测到就自动重取一次，用户不必手动重新解析；新版返回的每步都有 sql_links，不会反复请求。
  const refreshedRef = useRef(false)
  useEffect(() => {
    if (refreshedRef.current || !plan) return
    const contexts = Object.values(dbaContext?.step_contexts || {})
    if (!contexts.length || contexts.some(c => !c.sql_links)) {
      refreshedRef.current = true
      void fetchDbaContext(plan)
    }
  }, [plan, dbaContext])

  const parse = async (): Promise<PlanResult | null> => {
    if (!planText.trim()) { setError('请粘贴执行计划文本，或切换到「自动获取」。'); return null }
    setParsing(true); setError('')
    try {
      const response = await api<PlanResult>('/api/sql/parse', { method: 'POST', body: JSON.stringify({ dialect, plan_text: planText, plan_format: 'text', sql }) })
      setPlan(response); setSelectedId(response.root.id)
      void fetchDbaContext(response)
      return response
    } catch (err) { setError(err instanceof Error ? err.message : '执行计划解析失败'); return null }
    finally { setParsing(false) }
  }

  const analyze = async () => {
    if (!sql.trim()) { setError('请先输入需要分析的 SQL。'); return }
    setLoading(true); setError('')
    try {
      let planData: PlanResult | undefined
      if (mode === 'text') {
        if (!planText.trim()) throw new Error('请粘贴执行计划文本，或切换到「自动获取」。')
        planData = await api<PlanResult>('/api/sql/parse', { method: 'POST', body: JSON.stringify({ dialect, plan_text: planText, plan_format: 'text', sql }) }) || undefined
      }
      const response = await api<AnalysisResponse>('/api/sql/analyze', { method: 'POST', body: JSON.stringify({ dialect, explain_mode: mode, sql, plan_text: planText, plan_format: 'text', plan_data: planData, connection: mode === 'auto' ? connection : undefined, model, analysis_detail: detail, output_language: settings.output_language, enable_web_search: webSearch && settings.search_configured, custom_prompt: settings.custom_system_prompt }) })
      selectResult(response)
      setTimeout(() => document.getElementById('analysis-results')?.scrollIntoView({ behavior: 'smooth', block: 'start' }), 100)
    } catch (err) { setError(err instanceof Error ? err.message : '分析失败') }
    finally { setLoading(false) }
  }

  const loadSample = () => {
    const sample = samples[dialect] || samples.mysql
    setSql(sample.sql); setPlanText(sample.plan); setPlan(null); setResult(null); setDbaContext(null); setError(''); setMode('text')
  }

  // 手动清空工作台：连本地保存的内容一起清掉，回到空白状态
  const resetLab = () => {
    try { localStorage.removeItem(STORAGE_KEY) } catch { /* 忽略 */ }
    setSql(''); setPlanText(''); setPlan(null); setResult(null); setDbaContext(null); setSelectedId(null)
    setError(''); setMode('text')
  }

  const uploadPlan = async (file?: File) => {
    if (!file) return
    if (file.size > 10 * 1024 * 1024) { setError('执行计划文件不能超过 10 MB。'); return }
    const text = await file.text()
    setPlanText(text); setMode('text'); setPlan(null); setResult(null); setDbaContext(null)
    if (planFileRef.current) planFileRef.current.value = ''
  }

  return (
    <div className="sql-lab page-enter">
      <div className="sql-toolbar panel">
        <div className="sql-toolbar-main"><span className="toolbar-label"><Database size={15} />数据库</span><select value={dialect} onChange={e => { const next = e.target.value as Dialect; setDialect(next); setPlan(null); setResult(null); setConnection(prev => ({ ...prev, port: defaultPort(next) })) }}><option value="mysql">MySQL</option><option value="oceanbase_mysql">OceanBase · MySQL</option><option value="oceanbase_oracle">OceanBase · Oracle</option><option value="oracle">Oracle</option><option value="postgresql">PostgreSQL</option><option value="dameng">达梦 DM8</option></select><span className="toolbar-separator" /><div className="segmented small"><button className={mode === 'text' ? 'active' : ''} onClick={() => setMode('text')}><FileInput size={13} />文本解析</button><button className={mode === 'auto' ? 'active' : ''} onClick={() => setMode('auto')}><Link2 size={13} />自动获取</button></div></div>
        <div className="sql-toolbar-actions"><button className="button ghost small" onClick={loadSample}><WandSparkles size={14} />填入示例</button><button className="button ghost small" onClick={resetLab} title="清空 SQL、执行计划与分析结果"><RotateCcw size={14} />清空工作台</button><button className="button secondary small" disabled={mode === 'auto' || parsing || loading} onClick={parse}>{parsing ? <LoaderCircle className="spin" size={14} /> : <ScanSearch size={14} />}仅解析计划</button><button className="button primary analyze-button" disabled={loading} onClick={analyze}>{loading ? <LoaderCircle className="spin" size={16} /> : <Sparkles size={16} />}{loading ? '正在分析…' : '开始智能分析'}<span>⌘ ↵</span></button></div>
      </div>

      <div className="sql-input-grid">
        <section className="panel editor-panel">
          <div className="editor-header"><div><span className="window-dot red" /><span className="window-dot yellow" /><span className="window-dot green" /></div><strong><FileCode2Icon />原始 SQL</strong><span>{sql.length} 字符</span></div>
          <textarea className="code-editor sql-editor" spellCheck={false} value={sql} onChange={e => setSql(e.target.value)} onKeyDown={e => { if ((e.metaKey || e.ctrlKey) && e.key === 'Enter') analyze() }} placeholder={'-- 在这里粘贴需要分析的 SQL\nSELECT *\nFROM your_table\nWHERE ...;'} />
          <div className="editor-footer"><span>支持 SELECT / INSERT / UPDATE / DELETE</span><span>Ctrl / ⌘ + Enter 开始分析</span></div>
        </section>
        <section className="panel editor-panel">
          <div className="editor-header"><div><Braces size={14} /><strong>执行计划</strong><span className="format-badge">EXPLAIN</span></div><input ref={planFileRef} type="file" hidden accept=".txt,.json,.xml,.out,.log" onChange={e => uploadPlan(e.target.files?.[0])} /><button onClick={() => planFileRef.current?.click()}><FileUp size={13} />导入文件</button></div>
          {mode === 'text' ? <textarea className="code-editor plan-editor" spellCheck={false} value={planText} onChange={e => setPlanText(e.target.value)} placeholder={'粘贴 EXPLAIN / EXPLAIN ANALYZE 的输出\n\n支持 MySQL 表格、OceanBase 计划、Oracle 树形文本、PostgreSQL 文本、达梦 #OP 计划或 JSON…'} /> : <div className="connection-form"><div className="connection-tip"><Link2 size={15} /><span>后端将建立<b>只读连接</b>，仅执行 EXPLAIN{dialect === 'dameng' ? ' / EXPLAIN FOR' : ''}，不执行原始 SQL。{dialect === 'dameng' ? '达梦需安装 dmPython 驱动。' : ''}</span></div><div className="form-grid compact"><label className="field-label">主机<input value={connection.host} onChange={e => updateConnection('host', e.target.value)} /></label><label className="field-label">端口<input type="number" value={connection.port} onChange={e => updateConnection('port', Number(e.target.value))} /></label><label className="field-label">用户名<input value={connection.username} onChange={e => updateConnection('username', e.target.value)} autoComplete="off" /></label><label className="field-label">密码<input type="password" value={connection.password} onChange={e => updateConnection('password', e.target.value)} autoComplete="new-password" /></label><label className="field-label full">{dialect === 'dameng' ? '模式名（可选）' : '数据库 / Service Name'}<input value={connection.database} onChange={e => updateConnection('database', e.target.value)} /></label></div></div>}
          <div className="editor-footer"><span>{mode === 'text' ? '纯文本解析 · 无需连接数据库' : '连接信息不会被保存'}</span><span>{planText.split('\n').length} 行</span></div>
        </section>
      </div>

      <section className="analysis-config panel">
        <button className="config-toggle" onClick={() => setConfigOpen(!configOpen)}><span><Settings2 size={15} />分析配置</span><span>{model} · {detail}<ChevronDown className={configOpen ? 'rotated' : ''} size={15} /></span></button>
        {configOpen && <div className="config-content"><label className="field-label">分析模型<select value={model} onChange={e => setModel(e.target.value)}><option value={settings.default_model}>{defaultModel(settings)}</option>{settings.model_name !== settings.default_model && <option value={settings.model_name}>{settings.model_name}</option>}</select></label><label className="field-label">报告详细程度<select value={detail} onChange={e => setDetail(e.target.value)}><option>简洁</option><option>详细</option><option>专家级</option></select></label><label className={`switch-row ${!settings.search_configured ? 'disabled' : ''}`}><span><span>联网补充资料<small>{settings.search_configured ? '搜索相关诊断资料' : '尚未配置搜索服务'}</small></span></span><input type="checkbox" disabled={!settings.search_configured} checked={webSearch} onChange={e => setWebSearch(e.target.checked)} /></label></div>}
      </section>
      {error && <div className="inline-error sql-error"><AlertCircle size={16} />{error}</div>}
      <div className="lab-save-hint">这里的 SQL、执行计划和分析结果会自动保留，切换页面或刷新后回来还在；点「清空工作台」可重新开始。</div>

      <div id="analysis-results" className="results-heading"><div><span className="eyebrow"><ScanSearch size={13} /> PLAN VISUALIZATION</span><h2>每一步在干嘛，正常还是异常，一眼看清</h2></div>{result && <span className="result-ready"><span />分析完成</span>}</div>
      {plan && <PlanVerdict plan={plan} />}
      <div className="sql-result-grid">
        <section className="panel plan-panel"><div className="result-panel-header"><div><ListTreeIcon /><h3>执行计划流程</h3></div><span>点一步，讲一步</span></div><PlanGraph plan={plan} analysis={result?.analysis || null} selectedId={selectedId} onSelect={setSelectedId} stepContexts={dbaContext?.step_contexts} /></section>
        <section className="panel ai-panel"><div className="result-panel-header"><div><Sparkles size={16} /><h3>AI 诊断与优化</h3></div><span>用大白话讲，不用术语</span></div><AnalysisPanel analysis={result?.analysis || null} loading={loading} onSelectNode={id => { setSelectedId(id); document.querySelector('.plan-panel')?.scrollIntoView({ behavior: 'smooth', block: 'nearest' }) }} /></section>
      </div>
    </div>
  )
}

// 整份计划的体检结论：先看正常还是异常，再给 DBA 的第一步动作（优先不改 SQL）
function PlanVerdict({ plan }: { plan: PlanResult }) {
  const nodes: PlanNode[] = []
  const collect = (n: PlanNode) => { nodes.push(n); n.children.forEach(collect) }
  collect(plan.root)
  const abnormal = nodes.filter(n => statusOf(n) === 'abnormal')
  const attention = nodes.filter(n => statusOf(n) === 'attention')
  const level = abnormal.length ? 'abnormal' : attention.length ? 'attention' : 'normal'
  const headline = abnormal.length ? '这份计划有问题，建议处理' : attention.length ? '这份计划大体正常，有几处要留意' : '这份计划没发现明显问题'
  const first = abnormal[0] || attention[0]
  return <div className={`plan-verdict ${level}`}>
    <div className="verdict-top"><span className="verdict-badge">{statusLabel[level]}</span><strong>{headline}</strong></div>
    <p>共 {nodes.length} 步：异常 <b>{abnormal.length}</b> 步、要留意 <b>{attention.length}</b> 步、正常 <b>{nodes.length - abnormal.length - attention.length}</b> 步。按 DBA 思路处理，先不动 SQL。</p>
    {first && <p className="verdict-first">最该先看：<code>{first.operation}</code> —— {first.plain_reason || '这一步开销偏大。'}{first.plain_fix ? ` ${first.plain_fix}` : ''}</p>}
  </div>
}

function FileCode2Icon() { return <span className="file-code-icon">&lt;/&gt;</span> }
function ListTreeIcon() { return <span className="tree-icon">⌘</span> }
