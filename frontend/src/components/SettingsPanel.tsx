import { useEffect, useState } from 'react'
import { Bot, CheckCircle2, ChevronDown, DatabaseZap, KeyRound, LoaderCircle, RotateCcw, Save, Search, SlidersHorizontal, TestTube2 } from 'lucide-react'
import { api } from '../api'
import type { Settings } from '../types'

type TestKind = 'llm' | 'search' | 'embedding' | 'dameng'

const emptySettings: Partial<Settings> = {
  llm_provider: 'openai', api_key: '', base_url: 'https://api.openai.com/v1', model_name: 'gpt-4o',
  embedding_provider: 'local', local_model_dir: './models/bge-small-zh-v1.5',
  embedding_api_key: '', embedding_base_url: 'https://api.openai.com/v1', embedding_model: 'text-embedding-3-small',
  vector_db: 'dameng', persist_dir: './data/chroma',
  dameng_host: '127.0.0.1', dameng_port: 5236, dameng_user: 'SYSDBA', dameng_password: '',
  dameng_schema: 'SYSDBA', dameng_table: 'DBWHISPER_KNOWLEDGE', dameng_vector_index: false,
  chunk_size: 1000, chunk_overlap: 200, chunk_strategy: 'recursive', strict_grounding: true, min_relevance: 0.45, top_k: 4,
  fetch_k: 20, score_threshold: 0, enable_rerank: false, rerank_top_n: 4,
  default_model: 'gpt-4o', deep_think_model: 'gpt-4o', max_history: 10, timeout: 120, max_retries: 3,
  embedding_batch_size: 32, default_dialect: 'mysql', enable_web_search: false, search_provider: 'tavily',
  search_api_key: '', search_top_n: 5, search_timeout: 10, output_language: '中文', analysis_detail: '详细',
  azure_api_version: '2024-02-01', azure_deployment: '', azure_embedding_deployment: '',
}

// 读取配置时清空所有密钥输入框，留空表示沿用服务端已保存的值
const maskSecrets = (data: Settings): Partial<Settings> => ({
  ...data, api_key: '', embedding_api_key: '', search_api_key: '', dameng_password: '',
})

export default function SettingsPanel({ onSaved }: { onSaved: (settings: Settings) => void }) {
  const [form, setForm] = useState<Partial<Settings>>(emptySettings)
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [testing, setTesting] = useState<TestKind | ''>('')
  const [modelInfo, setModelInfo] = useState<{ exists: boolean; dimension: number; size_mb: number; model_name: string } | null>(null)
  const [notice, setNotice] = useState<{ type: 'success' | 'error'; text: string } | null>(null)
  // 测试结果按「哪个按钮触发」就近展示，避免页面滚动后顶部提示条落在视口外看不到
  const [testResult, setTestResult] = useState<{ kind: TestKind; type: 'success' | 'error'; text: string } | null>(null)

  // 渲染某个测试按钮旁的内联结果提示（复用 .notice 配色，加淡入动画）
  const inlineResult = (kind: TestKind) => testResult?.kind === kind
    ? <div className={`notice page-enter test-result ${testResult.type}`} role="status">
        {testResult.type === 'success' ? <CheckCircle2 size={17} /> : <KeyRound size={17} />}{testResult.text}
      </div>
    : null

  useEffect(() => {
    api<Settings>('/api/settings').then(data => setForm(maskSecrets(data)))
      .catch(error => setNotice({ type: 'error', text: error.message })).finally(() => setLoading(false))
    // 读取项目内置本地 Embedding 模型状态，供页面展示
    api<typeof modelInfo>('/api/embedding/info').then(setModelInfo).catch(() => {})
  }, [])

  const set = <K extends keyof Settings>(key: K, value: Settings[K]) => setForm(prev => ({ ...prev, [key]: value }))
  const num = (key: keyof Settings) => (e: React.ChangeEvent<HTMLInputElement>) => setForm(prev => ({ ...prev, [key]: Number(e.target.value) }))

  const save = async () => {
    setSaving(true); setNotice(null)
    try {
      const result = await api<Settings>('/api/settings', { method: 'PUT', body: JSON.stringify(form) })
      onSaved(result)
      setForm(prev => ({ ...prev, ...maskSecrets(result) }))
      setNotice({ type: 'success', text: '配置已保存，后续问答与分析将使用新配置。' })
      return result
    } catch (error) { setNotice({ type: 'error', text: error instanceof Error ? error.message : '保存失败' }); return null }
    finally { setSaving(false) }
  }

  // 测试前先保存当前表单，保证服务端测试的是最新参数
  // 结果不再只写在页面顶部，而是显示在被点击的按钮旁边，滚动到任何位置都能看见
  const test = async (kind: TestKind) => {
    setTestResult(null)
    const saved = await save()
    if (!saved) {
      setTestResult({ kind, type: 'error', text: '配置保存失败，测试未执行，请检查上方错误提示。' })
      return
    }
    setTesting(kind); setNotice(null)
    try {
      const result = await api<{ message: string }>(`/api/test-${kind}`, { method: 'POST' })
      setTestResult({ kind, type: 'success', text: result.message })
    } catch (error) {
      setTestResult({ kind, type: 'error', text: error instanceof Error ? error.message : '测试失败' })
    } finally { setTesting('') }
  }

  const reset = async () => {
    if (!window.confirm('确定恢复默认配置吗？已保存的 API Key 与达梦密码也会被清除。')) return
    try { const result = await api<Settings>('/api/settings/reset', { method: 'POST' }); setForm(maskSecrets(result)); onSaved(result); setNotice({ type: 'success', text: '已恢复默认配置。' }) }
    catch (error) { setNotice({ type: 'error', text: error instanceof Error ? error.message : '重置失败' }) }
  }

  if (loading) return <div className="page-loading"><LoaderCircle className="spin" size={24} />正在读取配置…</div>

  return (
    <form className="settings-page page-enter" onSubmit={e => { e.preventDefault(); save() }}>
      <div className="page-heading"><div><span className="eyebrow"><SlidersHorizontal size={13} /> PREFERENCES</span><h2>让工具按你的方式工作</h2><p>模型、检索策略和输出偏好都可以在这里调整。敏感密钥仅保存在本地。</p></div><button type="button" className="button ghost" onClick={reset}><RotateCcw size={15} />恢复默认</button></div>
      {notice && <div className={`notice ${notice.type}`}>{notice.type === 'success' ? <CheckCircle2 size={17} /> : <KeyRound size={17} />}{notice.text}</div>}

      <section className="settings-section panel">
        <div className="settings-section-head"><span className="section-icon violet"><Bot size={19} /></span><div><h3>大语言模型</h3><p>用于知识问答与 SQL 智能诊断，兼容 OpenAI API 协议。</p></div><button type="button" className="button small secondary" onClick={() => test('llm')} disabled={Boolean(testing)}>{testing === 'llm' ? <LoaderCircle className="spin" size={14} /> : <TestTube2 size={14} />}测试连接</button></div>
        {inlineResult('llm')}
        <div className="segmented"><button type="button" className={form.llm_provider === 'openai' ? 'active' : ''} onClick={() => set('llm_provider', 'openai')}>OpenAI / 兼容服务</button><button type="button" className={form.llm_provider === 'azure' ? 'active' : ''} onClick={() => set('llm_provider', 'azure')}>Azure OpenAI</button></div>
        <div className="form-grid">
          <label className="field-label full">API Key<div className="input-with-icon"><KeyRound size={15} /><input type="password" value={form.api_key || ''} onChange={e => set('api_key', e.target.value)} placeholder={form.has_api_key ? '已保存，留空表示不修改' : 'sk-...'} /></div></label>
          <label className="field-label full">Base URL<input value={form.base_url || ''} onChange={e => set('base_url', e.target.value)} placeholder={form.llm_provider === 'azure' ? 'https://你的资源.openai.azure.com/' : 'https://api.openai.com/v1'} /><small>可填写 DeepSeek、通义、Kimi 或本地 Ollama 的 OpenAI 兼容地址。</small></label>
          <label className="field-label">默认模型<input value={form.default_model || ''} onChange={e => set('default_model', e.target.value)} placeholder="gpt-4o" /></label>
          <label className="field-label">深度思考模型<input value={form.deep_think_model || ''} onChange={e => set('deep_think_model', e.target.value)} placeholder="可与默认模型相同" /></label>
          {form.llm_provider === 'azure' && <><label className="field-label">Azure Deployment<input value={form.azure_deployment || ''} onChange={e => set('azure_deployment', e.target.value)} /></label><label className="field-label">API Version<input value={form.azure_api_version || ''} onChange={e => set('azure_api_version', e.target.value)} /></label></>}
        </div>
      </section>

      <section className="settings-section panel">
        <div className="settings-section-head"><span className="section-icon cyan"><DatabaseZap size={19} /></span><div><h3>Embedding 与向量库</h3><p>Embedding 将文本转成向量；向量库决定这些向量存放在达梦数据库还是本机文件。</p></div><button type="button" className="button small secondary" onClick={() => test('embedding')} disabled={Boolean(testing)}>{testing === 'embedding' ? <LoaderCircle className="spin" size={14} /> : <TestTube2 size={14} />}测试 Embedding</button></div>
        {inlineResult('embedding')}
        <div className="segmented"><button type="button" className={form.embedding_provider === 'local' ? 'active' : ''} onClick={() => set('embedding_provider', 'local')}>本地模型（项目内置 · 推荐）</button><button type="button" className={form.embedding_provider === 'api' ? 'active' : ''} onClick={() => set('embedding_provider', 'api')}>外部 API</button></div>
        {form.embedding_provider === 'local' ? (
          <div className="form-grid">
            <label className="field-label full">本地模型目录<input value={form.local_model_dir || ''} onChange={e => set('local_model_dir', e.target.value)} /><small>随项目提供 BGE-small-zh ONNX 模型，完全离线运行，无需任何 Embedding Key。</small></label>
            {modelInfo && <div className="field-warning">{modelInfo.exists ? `已就绪：${modelInfo.model_name} · ${modelInfo.dimension} 维 · ${modelInfo.size_mb} MB（CPU 本地推理）` : '未找到本地模型文件，请检查 models/bge-small-zh-v1.5 目录，或切换为外部 API。'}</div>}
          </div>
        ) : (
          <div className="form-grid">
            <label className="field-label">Embedding 模型<input value={form.embedding_model || ''} onChange={e => set('embedding_model', e.target.value)} /></label>
            <label className="field-label">独立 API Key（可选）<input type="password" value={form.embedding_api_key || ''} onChange={e => set('embedding_api_key', e.target.value)} placeholder={form.has_embedding_key ? '已保存，留空不修改' : '默认复用大模型 Key'} /></label>
            <label className="field-label full">Embedding Base URL（可选）<input value={form.embedding_base_url || ''} onChange={e => set('embedding_base_url', e.target.value)} placeholder="默认复用大模型 Base URL" /></label>
            {form.llm_provider === 'azure' && <label className="field-label">Azure Embedding Deployment<input value={form.azure_embedding_deployment || ''} onChange={e => set('azure_embedding_deployment', e.target.value)} /></label>}
            <div className="field-warning">DeepSeek 等仅提供对话的服务不支持 Embedding 接口，会报 404。若使用外部 API，请单独填写支持 /embeddings 的地址与模型；更推荐直接切回「本地模型」。</div>
          </div>
        )}
        <div className="form-grid" style={{ marginTop: 14 }}>
          <label className="field-label full">向量数据库<select value={form.vector_db} onChange={e => set('vector_db', e.target.value as Settings['vector_db'])}><option value="dameng">达梦 DM9 · 原生 VECTOR 向量表（推荐）</option><option value="chroma">本地 Chroma 文件库</option><option value="faiss">本地 FAISS 索引</option></select></label>
        </div>
        {form.vector_db === 'dameng' ? (
          <>
            <div className="form-grid compact">
              <label className="field-label">主机<input value={form.dameng_host || ''} onChange={e => set('dameng_host', e.target.value)} /></label>
              <label className="field-label">端口<input type="number" value={form.dameng_port || 5236} onChange={num('dameng_port')} /></label>
              <label className="field-label">用户名<input value={form.dameng_user || ''} onChange={e => set('dameng_user', e.target.value)} /></label>
              <label className="field-label">密码<input type="password" value={form.dameng_password || ''} onChange={e => set('dameng_password', e.target.value)} placeholder={form.has_dameng_password ? '已保存，留空不修改' : 'SYSDBA 密码'} autoComplete="new-password" /></label>
              <label className="field-label">模式名<input value={form.dameng_schema || ''} onChange={e => set('dameng_schema', e.target.value)} /></label>
              <label className="field-label">向量表名<input value={form.dameng_table || ''} onChange={e => set('dameng_table', e.target.value)} /></label>
            </div>
            <label className="switch-row standalone"><span><span>创建 HNSW 向量索引<small>数据量大时开启可加速检索；首次灌数建议先关闭，导入完成后再开启。</small></span></span><input type="checkbox" checked={form.dameng_vector_index || false} onChange={e => set('dameng_vector_index', e.target.checked)} /></label>
            <div className="test-action-row"><button type="button" className="button small secondary" onClick={() => test('dameng')} disabled={Boolean(testing)}>{testing === 'dameng' ? <LoaderCircle className="spin" size={14} /> : <TestTube2 size={14} />}测试达梦连接</button>{testing === 'dameng' && <span className="test-pending">正在连接达梦数据库…</span>}</div>
            {inlineResult('dameng')}
          </>
        ) : (
          <label className="field-label">本地存储目录<input value={form.persist_dir || ''} onChange={e => set('persist_dir', e.target.value)} /></label>
        )}
        <div className="field-warning">切换 Embedding 方式、模型或向量库后，已有文档需要重新上传才能应用新配置。</div>
      </section>

      <section className="settings-section panel">
        <div className="settings-section-head"><span className="section-icon amber"><SlidersHorizontal size={19} /></span><div><h3>RAG 检索策略</h3><p>切片决定知识粒度，Top K 决定送给模型的资料数量，严谨模式决定回答能否"自由发挥"。</p></div></div>
        <div className="form-grid compact">
          <label className="field-label">切片策略<select value={form.chunk_strategy || 'recursive'} onChange={e => set('chunk_strategy', e.target.value as Settings['chunk_strategy'])}><option value="recursive">递归字符切分（默认 · 紧凑）</option><option value="heading">章节感知切分（可追溯性最好）</option><option value="sentence">整句聚合切分</option><option value="fixed">固定长度滑窗（对照用）</option></select><small>切换后需重新上传文档才会应用；可在「知识库」页用切片方案对比先看效果。</small></label>
          <label className="field-label">最低相关度门槛<input type="number" min={0} max={1} step={0.05} value={form.min_relevance ?? 0.45} onChange={num('min_relevance')} /><small>严格模式下低于此分数的片段不会送进模型，避免弱相关内容诱发臆测。</small></label>
        </div>
        <label className="switch-row standalone"><span><span>严谨依据模式<small>回答只能引用检索到的知识片段、逐句标注 [资料N]，无依据直接拒答；联网资料与历史对话不作为事实来源。</small></span></span><input type="checkbox" checked={form.strict_grounding ?? true} onChange={e => set('strict_grounding', e.target.checked)} /></label>
        <div className="range-settings">
          <RangeField label="切片大小" hint="每个知识片段的最大字符数" value={form.chunk_size || 1000} min={200} max={4000} step={100} onChange={v => set('chunk_size', v)} />
          <RangeField label="切片重叠" hint="相邻片段保留上下文，避免语义被截断" value={form.chunk_overlap || 200} min={0} max={1000} step={50} onChange={v => set('chunk_overlap', v)} />
          <RangeField label="Top K" hint="每次回答使用的知识片段数" value={form.top_k || 4} min={1} max={20} onChange={v => set('top_k', v)} />
          <RangeField label="候选数量 Fetch K" hint="MMR 检索时的初始候选数量" value={form.fetch_k || 20} min={4} max={100} onChange={v => set('fetch_k', v)} />
        </div>
        <div className="form-grid compact"><label className="field-label">相似度阈值<input type="number" min={0} max={1} step={0.05} value={form.score_threshold ?? 0} onChange={num('score_threshold')} /><small>0 表示不按阈值过滤。</small></label><label className="field-label">重排后保留数量<input type="number" min={1} max={20} value={form.rerank_top_n || 4} onChange={num('rerank_top_n')} /></label></div>
        <label className="switch-row standalone"><span><span>启用本地重排<small>使用 CrossEncoder 对候选片段重新排序；需额外安装 sentence-transformers，首次使用需下载模型。</small></span></span><input type="checkbox" checked={form.enable_rerank || false} onChange={e => set('enable_rerank', e.target.checked)} /></label>
      </section>

      <section className="settings-section panel">
        <div className="settings-section-head"><span className="section-icon blue"><Search size={19} /></span><div><h3>联网搜索</h3><p>可选功能。为问答与 SQL 分析补充最新公开资料。</p></div><button type="button" className="button small secondary" onClick={() => test('search')} disabled={Boolean(testing)}>{testing === 'search' ? <LoaderCircle className="spin" size={14} /> : <TestTube2 size={14} />}测试连接</button></div>
        {inlineResult('search')}
        <label className="switch-row standalone"><span><span>默认启用联网搜索<small>也可以在问答或 SQL 工作台中按次开关。</small></span></span><input type="checkbox" checked={form.enable_web_search || false} onChange={e => set('enable_web_search', e.target.checked)} /></label>
        <div className="form-grid"><label className="field-label">搜索服务<select value={form.search_provider} onChange={e => set('search_provider', e.target.value as Settings['search_provider'])}><option value="tavily">Tavily</option><option value="serper">Serper</option><option value="bing">Bing</option></select></label><label className="field-label">Search API Key<input type="password" value={form.search_api_key || ''} onChange={e => set('search_api_key', e.target.value)} placeholder={form.has_search_key ? '已保存，留空不修改' : '输入搜索服务密钥'} /></label><label className="field-label">结果数量<input type="number" min={1} max={20} value={form.search_top_n || 5} onChange={num('search_top_n')} /></label><label className="field-label">超时时间（秒）<input type="number" min={1} max={60} value={form.search_timeout || 10} onChange={num('search_timeout')} /></label></div>
      </section>

      <details className="settings-section panel advanced-settings"><summary><div className="settings-section-head"><span className="section-icon gray"><ChevronDown size={19} /></span><div><h3>高级选项</h3><p>历史轮数、超时重试、SQL 输出语言与详细程度。</p></div></div></summary><div className="form-grid"><label className="field-label">历史对话轮数<input type="number" value={form.max_history || 10} onChange={num('max_history')} /></label><label className="field-label">请求超时（秒）<input type="number" value={form.timeout || 120} onChange={num('timeout')} /></label><label className="field-label">失败重试次数<input type="number" value={form.max_retries ?? 3} onChange={num('max_retries')} /></label><label className="field-label">Embedding 批大小<input type="number" value={form.embedding_batch_size || 32} onChange={num('embedding_batch_size')} /></label><label className="field-label">SQL 输出语言<input value={form.output_language || '中文'} onChange={e => set('output_language', e.target.value)} /></label><label className="field-label">分析详细程度<select value={form.analysis_detail} onChange={e => set('analysis_detail', e.target.value)}><option>简洁</option><option>详细</option><option>专家级</option></select></label><label className="field-label full">自定义分析提示词（可选）<textarea rows={4} value={form.custom_system_prompt || ''} onChange={e => set('custom_system_prompt', e.target.value)} placeholder="补充团队规范或重点关注方向…" /></label></div></details>

      <div className="settings-savebar"><span><KeyRound size={14} />API Key 仅存储在服务端本地配置文件</span><button className="button primary" type="submit" disabled={saving}>{saving ? <LoaderCircle className="spin" size={16} /> : <Save size={16} />}{saving ? '正在保存…' : '保存全部配置'}</button></div>
    </form>
  )
}

function RangeField({ label, hint, value, min, max, step = 1, onChange }: { label: string; hint: string; value: number; min: number; max: number; step?: number; onChange: (value: number) => void }) {
  return <label className="range-field"><span><strong>{label}</strong><output>{value}</output></span><small>{hint}</small><input type="range" min={min} max={max} step={step} value={value} onChange={e => onChange(Number(e.target.value))} /></label>
}
