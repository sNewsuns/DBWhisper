import { useCallback, useEffect, useRef, useState } from 'react'
import { Activity, Database, FileCheck2, FileUp, FolderOpen, GitBranch, Layers, LoaderCircle, Search, ShieldCheck, Trash2, UploadCloud } from 'lucide-react'
import { api, uploadFile } from '../api'

type KnowledgeStats = { document_count: number; chunk_count: number; db_type: string }
type UploadState = { name: string; status: 'uploading' | 'done' | 'error'; message: string; chunks?: number }
type DocRecord = {
  doc_id: string; filename: string; doc_key: string; version: string; file_hash: string
  size_bytes: number; chunk_count: number; chunk_count_actual: number; strategy: string
  uploaded_at: string; status: 'active' | 'superseded'; in_sync: boolean; replaces?: string
}
type DocList = { documents: DocRecord[]; document_count: number; chunk_total: number; registry_path: string; version_channel: string }
type Health = {
  chunk_count: number; length_median: number; length_std: number; broken_tail_ratio: number
  noise_ratio: number; page_coverage: number; overlap_ratio: number; strategy: string
  chunk_size: number; chunk_overlap: number; advice: string[]
}
type VerifyHit = { index: number; score: number; passes: boolean; filename?: string; version?: string; page?: number | null; section?: string; snippet: string }
type VerifyResult = { hits: VerifyHit[]; passed_count: number; grounded: boolean; min_relevance: number; advice: string }
type StrategyMetric = {
  strategy: string; label: string; chunk_count: number; length_median: number; length_std: number
  broken_tail_ratio: number; noise_ratio: number; page_coverage: number; overlap_ratio: number; samples: string[]
}
type PreviewResult = { filename: string; strategies: StrategyMetric[]; current_strategy: string; verdict: string }
type ChunkInspect = { filename: string; version: string; total: number; chunks: { id: string; char_count: number; page?: number | null; section?: string; preview: string }[] }

const strategyLabel: Record<string, string> = { recursive: '递归字符', sentence: '整句聚合', heading: '章节感知', fixed: '固定滑窗' }
const pct = (v: number) => `${Math.round(v * 100)}%`

export default function KnowledgePanel() {
  const [stats, setStats] = useState<KnowledgeStats>({ document_count: 0, chunk_count: 0, db_type: 'chroma' })
  const [uploads, setUploads] = useState<UploadState[]>([])
  const [dragging, setDragging] = useState(false)
  const [clearing, setClearing] = useState(false)
  const [docs, setDocs] = useState<DocList | null>(null)
  const [showHistory, setShowHistory] = useState(false)
  const [health, setHealth] = useState<Health | null>(null)
  const [inspect, setInspect] = useState<{ doc_id: string; data: ChunkInspect } | null>(null)
  const [question, setQuestion] = useState('')
  const [verify, setVerify] = useState<VerifyResult | null>(null)
  const [verifying, setVerifying] = useState(false)
  const [preview, setPreview] = useState<PreviewResult | null>(null)
  const [previewing, setPreviewing] = useState(false)
  const [notice, setNotice] = useState<{ type: 'success' | 'error'; text: string } | null>(null)
  const inputRef = useRef<HTMLInputElement>(null)
  const previewRef = useRef<HTMLInputElement>(null)

  const loadStats = useCallback(async () => {
    try { setStats(await api<KnowledgeStats>('/api/knowledge/stats')) } catch { /* 设置未就绪时保持空状态 */ }
  }, [])
  const loadDocs = useCallback(async () => {
    try { setDocs(await api<DocList>(`/api/knowledge/documents?include_history=${showHistory}`)) } catch { setDocs(null) }
  }, [showHistory])
  const loadHealth = useCallback(async () => {
    try { setHealth(await api<Health>('/api/knowledge/health')) } catch { setHealth(null) }
  }, [])
  const refresh = useCallback(() => { loadStats(); loadDocs(); loadHealth() }, [loadStats, loadDocs, loadHealth])
  useEffect(() => { refresh() }, [refresh])

  const upload = async (files: File[]) => {
    if (!files.length) return
    for (const file of files) {
      setUploads(prev => [...prev.filter(item => item.name !== file.name), { name: file.name, status: 'uploading', message: '正在解析与建立索引…' }])
      try {
        const data = new FormData()
        data.append('file', file)
        const result = await uploadFile<{ message: string; chunk_count?: number; version?: string; replaced?: string; warning?: string }>('/api/knowledge/upload', data)
        const extra = result.replaced ? `，已下线旧版本 ${result.replaced}` : ''
        setUploads(prev => prev.map(item => item.name === file.name ? { ...item, status: 'done', message: result.message + extra, chunks: result.chunk_count } : item))
        setNotice({ type: result.warning ? 'error' : 'success', text: result.warning || `已索引 ${file.name}${result.version && result.version !== '未标注' ? ` · ${result.version}` : ''}` })
      } catch (error) {
        setUploads(prev => prev.map(item => item.name === file.name ? { ...item, status: 'error', message: error instanceof Error ? error.message : '上传失败' } : item))
      }
    }
    refresh()
  }

  const clear = async () => {
    if (!window.confirm('确定清空整个知识库吗？所有文档、版本记录和向量索引都会被删除，此操作无法撤销。')) return
    setClearing(true)
    try { await api('/api/knowledge', { method: 'DELETE' }); setUploads([]); setInspect(null); refresh() }
    catch (error) { setNotice({ type: 'error', text: error instanceof Error ? error.message : '清空失败' }) }
    finally { setClearing(false) }
  }

  const removeDoc = async (doc: DocRecord) => {
    if (!window.confirm(`确定从知识库删除「${doc.filename}」（${doc.version}）吗？只影响这一个文档。`)) return
    try { const r = await api<{ message: string }>(`/api/knowledge/documents/${doc.doc_id}`, { method: 'DELETE' }); setNotice({ type: 'success', text: r.message }); setInspect(null); refresh() }
    catch (error) { setNotice({ type: 'error', text: error instanceof Error ? error.message : '删除失败' }) }
  }

  const restoreDoc = async (doc: DocRecord) => {
    try { const r = await api<{ message: string }>(`/api/knowledge/documents/${doc.doc_id}/restore`, { method: 'POST' }); setNotice({ type: 'success', text: r.message }); refresh() }
    catch (error) { setNotice({ type: 'error', text: error instanceof Error ? error.message : '回滚失败' }) }
  }

  const toggleInspect = async (doc: DocRecord) => {
    if (inspect?.doc_id === doc.doc_id) { setInspect(null); return }
    try { setInspect({ doc_id: doc.doc_id, data: await api<ChunkInspect>(`/api/knowledge/chunks?doc_id=${doc.doc_id}&limit=8`) }) }
    catch (error) { setNotice({ type: 'error', text: error instanceof Error ? error.message : '读取切片失败' }) }
  }

  const doVerify = async () => {
    if (!question.trim()) return
    setVerifying(true); setVerify(null)
    try { setVerify(await api<VerifyResult>('/api/knowledge/verify', { method: 'POST', body: JSON.stringify({ query: question, top_k: 5 }) })) }
    catch (error) { setNotice({ type: 'error', text: error instanceof Error ? error.message : '验证失败' }) }
    finally { setVerifying(false) }
  }

  const doPreview = async (files: File[]) => {
    if (!files.length) return
    setPreviewing(true); setPreview(null)
    try {
      const data = new FormData(); data.append('file', files[0]); data.append('strategies', 'recursive,heading,sentence,fixed')
      setPreview(await uploadFile<PreviewResult>('/api/knowledge/chunk-preview', data))
    } catch (error) { setNotice({ type: 'error', text: error instanceof Error ? error.message : '切片对比失败' }) }
    finally { setPreviewing(false) }
  }

  return (
    <div className="knowledge-page page-enter">
      <div className="page-heading">
        <div><span className="eyebrow"><FolderOpen size={13} /> KNOWLEDGE BASE</span><h2>把你的经验，变成团队的答案</h2><p>上传数据库手册、优化笔记或故障复盘，系统会自动切分、登记版本并建立向量索引。</p></div>
        <button className="button danger-ghost" onClick={clear} disabled={clearing || stats.chunk_count === 0}>{clearing ? <LoaderCircle className="spin" size={15} /> : <Trash2 size={15} />}清空知识库</button>
      </div>
      {notice && <div className={`notice ${notice.type}`} role="status">{notice.text}</div>}
      <div className="stat-grid">
        <div className="stat-card"><span className="stat-icon purple"><FolderOpen size={20} /></span><div><strong>{stats.document_count}</strong><span>知识文档</span></div><small>当前生效版本</small></div>
        <div className="stat-card"><span className="stat-icon cyan"><Database size={20} /></span><div><strong>{stats.chunk_count}</strong><span>知识片段</span></div><small>用于语义检索的文本块</small></div>
        <div className="stat-card"><span className="stat-icon green"><FileCheck2 size={20} /></span><div><strong>{stats.db_type === 'dameng' ? '达梦 DM9' : stats.db_type === 'chroma' ? 'Chroma' : 'FAISS'}</strong><span>向量存储</span></div><small>数据保存在本地 / 达梦</small></div>
      </div>

      <section className="panel upload-panel">
        <div className={`drop-zone ${dragging ? 'dragging' : ''}`} onDragOver={e => { e.preventDefault(); setDragging(true) }} onDragLeave={() => setDragging(false)} onDrop={e => { e.preventDefault(); setDragging(false); upload(Array.from(e.dataTransfer.files)) }} onClick={() => inputRef.current?.click()}>
          <input ref={inputRef} type="file" multiple hidden accept=".pdf,.docx,.doc,.txt,.md,.markdown,.html,.htm,.json,.csv,.xlsx" onChange={e => upload(Array.from(e.target.files || []))} />
          <div className="upload-illustration"><UploadCloud size={32} /></div>
          <h3>拖拽文档到这里，或点击选择</h3>
          <p>支持 PDF、Word、Markdown、TXT、HTML、JSON、CSV、Excel</p>
          <button className="button secondary" type="button"><FileUp size={15} />选择文档</button>
          <small>单文件最大 100 MB · 文件名带 V1.2 / v2 会自动识别版本，同名新版本会替换旧版片段</small>
        </div>
      </section>

      {uploads.length > 0 && <section className="panel upload-history"><div className="panel-header"><h3>最近上传</h3><span>{uploads.length} 个文件</span></div>{uploads.map(item => <div className="upload-item" key={item.name}><span className={`file-state ${item.status}`}>{item.status === 'uploading' ? <LoaderCircle className="spin" size={17} /> : item.status === 'done' ? <FileCheck2 size={17} /> : <FileUp size={17} />}</span><div><strong>{item.name}</strong><span className={item.status === 'error' ? 'error-text' : ''}>{item.message}</span></div>{item.chunks != null && <span className="chunk-badge">{item.chunks} 个片段</span>}</div>)}</section>}

      {/* 已索引文档与版本维护 */}
      <section className="panel doc-panel">
        <div className="panel-header"><h3><GitBranch size={15} /> 已索引文档与版本</h3><div className="doc-head-actions"><button className="button ghost small" onClick={() => setShowHistory(!showHistory)}>{showHistory ? '只看当前版本' : '查看版本历史'}</button><button className="button ghost small" onClick={loadDocs}>刷新</button></div></div>
        {docs && docs.documents.length === 0 && <div className="empty-hint">还没有已索引文档，先上传一份资料吧。</div>}
        {docs && docs.documents.length > 0 && <div className="doc-list">
          <div className="doc-row doc-head"><span>文档 / 版本</span><span>片段</span><span>切片策略</span><span>上传时间</span><span>操作</span></div>
          {docs.documents.map(doc => <div className={`doc-row ${doc.status !== 'active' ? 'superseded' : ''}`} key={doc.doc_id}>
            <div className="doc-name"><strong title={doc.filename}>{doc.filename}</strong><span className="version-badge">{doc.version}</span>{doc.status !== 'active' && <span className="status-badge">历史版本</span>}{!doc.in_sync && <span className="status-badge warn">台账与库不一致</span>}<small>{doc.doc_key} · {(doc.size_bytes / 1024).toFixed(0)} KB</small></div>
            <span>{doc.chunk_count_actual} / {doc.chunk_count}</span>
            <span>{strategyLabel[doc.strategy] || doc.strategy}</span>
            <span className="doc-time">{doc.uploaded_at.replace('T', ' ').slice(0, 16)}</span>
            <div className="doc-actions">
              {doc.status === 'active' ? <><button className="button ghost small" onClick={() => toggleInspect(doc)}><Layers size={13} />切片</button><button className="button ghost small danger-text" onClick={() => removeDoc(doc)}><Trash2 size={13} />删除</button></>
                : <button className="button ghost small" onClick={() => restoreDoc(doc)}>回滚到此版本</button>}
            </div>
          </div>)}
        </div>}
        {docs && <div className="field-warning"><GitBranch size={12} /> {docs.version_channel}<br />台账文件：<code>{docs.registry_path}</code>，可直接纳入版本管理或备份。</div>}
        {inspect && <div className="inspect-block"><div className="panel-header"><h4>切片核对 · {inspect.data.filename}（{inspect.data.version}）</h4><span>共 {inspect.data.total} 片，显示前 {inspect.data.chunks.length} 片</span></div>{inspect.data.chunks.map(c => <div className="chunk-row" key={c.id}><span className="chunk-index">#{c.id.split('-').pop()}</span><span className="chunk-meta">{c.page ? `第 ${c.page} 页` : '无页码'}{c.section ? ` · ${c.section}` : ''} · {c.char_count} 字</span><p>{c.preview}…</p></div>)}</div>}
      </section>

      {/* 知识库体检、切片方案对比与检索验证 */}
      <section className="panel health-panel">
        <div className="panel-header"><h3><Activity size={15} /> 知识库体检与验证</h3><button className="button ghost small" onClick={loadHealth}>重新体检</button></div>
        {health && <div className="health-grid">
          <div><strong>{health.chunk_count}</strong><span>入库片段</span></div>
          <div><strong>{pct(health.broken_tail_ratio)}</strong><span>句子中间截断</span></div>
          <div><strong>{pct(health.noise_ratio)}</strong><span>页眉/目录噪声</span></div>
          <div><strong>{pct(health.page_coverage)}</strong><span>页码可追溯</span></div>
          <div><strong>{health.length_median}</strong><span>长度中位数</span></div>
          <div><strong>{pct(health.overlap_ratio)}</strong><span>相邻片段重叠</span></div>
        </div>}
        {health && <div className="field-warning"><ShieldCheck size={12} /> 当前策略「{strategyLabel[health.strategy] || health.strategy}」，chunk_size={health.chunk_size}、overlap={health.chunk_overlap}。{health.advice.map((a, i) => <div key={i}>· {a}</div>)}</div>}

        <div className="verify-row">
          <div className="verify-form"><input value={question} onChange={e => setQuestion(e.target.value)} onKeyDown={e => { if (e.key === 'Enter') doVerify() }} placeholder="输入一个想验证的问题，看它会命中哪些片段" /><button className="button secondary" onClick={doVerify} disabled={verifying}>{verifying ? <LoaderCircle className="spin" size={14} /> : <Search size={14} />}检索验证</button></div>
          {verify && <div className="verify-result"><div className={verify.grounded ? 'verify-ok' : 'verify-bad'}>{verify.grounded ? `✓ ${verify.passed_count} 个片段达到门槛（≥ ${verify.min_relevance}），可以据此作答` : '✗ 没有片段达到严谨门槛，严格模式下会拒答'}<small>{verify.advice}</small></div>{verify.hits.map(h => <div className="hit-row" key={h.index}><span className={`hit-score ${h.passes ? '' : 'low'}`}>{h.score.toFixed(4)}</span><div><span className="hit-meta">[资料{h.index}] {h.filename || '未知'} {h.version && h.version !== '未标注' ? `· ${h.version}` : ''}{h.page ? ` · 第 ${h.page} 页` : ''}{h.section ? ` · ${h.section}` : ''}</span><p>{h.snippet}…</p></div></div>)}</div>}
        </div>

        <div className="preview-row"><div><strong>切片方案对比</strong><small>选一份文档（不入库），直接对比四种切片策略的片段数、断句率与可追溯性。</small></div><button className="button ghost small" onClick={() => previewRef.current?.click()} disabled={previewing}>{previewing ? <LoaderCircle className="spin" size={14} /> : <FileUp size={14} />}选择文件做对比</button><input ref={previewRef} type="file" hidden accept=".pdf,.docx,.txt,.md,.markdown,.html,.htm,.json,.csv,.xlsx" onChange={e => doPreview(Array.from(e.target.files || []))} /></div>
        {preview && <div className="strategy-block"><div className="strategy-head"><span>策略</span><span>片段数</span><span>长度中位数</span><span>中间截断</span><span>噪声</span><span>页码覆盖</span><span>重叠</span></div>{preview.strategies.map(s => <div className={`strategy-row ${s.strategy === preview.current_strategy ? 'current' : ''}`} key={s.strategy}><span>{s.label}{s.strategy === preview.current_strategy && <em>当前</em>}</span><span>{s.chunk_count}</span><span>{s.length_median}</span><span>{pct(s.broken_tail_ratio)}</span><span>{pct(s.noise_ratio)}</span><span>{pct(s.page_coverage)}</span><span>{pct(s.overlap_ratio)}</span></div>)}<div className="field-warning">{preview.verdict}</div></div>}
      </section>

      <section className="knowledge-tips"><div><span>01</span><h4>上传领域资料</h4><p>优先选择官方文档、内部规范和经过验证的优化案例。</p></div><div><span>02</span><h4>调整检索参数</h4><p>在系统设置中调整切片策略、Top K 与严谨依据模式。</p></div><div><span>03</span><h4>开始有据可查的问答</h4><p>每个回答都会附上来源片段，便于核对原文。</p></div></section>
    </div>
  )
}
