import { useEffect, useRef, useState } from 'react'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { BookOpen, ChevronDown, FileUp, Globe2, History, LoaderCircle, MessageSquare, Send, Settings2, ShieldCheck, Sparkles, User, X } from 'lucide-react'
import { createSessionId, defaultModel, uploadFile } from '../api'
import type { ChatMessage, ChatResponse, Settings } from '../types'
import SourceCard from './SourceCard'

export default function ChatPanel({ settings }: { settings: Settings }) {
  const [sessionId, setSessionId] = useState(() => localStorage.getItem('dbwhisper_session') || createSessionId())
  const [messages, setMessages] = useState<ChatMessage[]>([])
  const [input, setInput] = useState('')
  const [model, setModel] = useState(settings.default_model)
  const [topK, setTopK] = useState(settings.top_k)
  const [deep, setDeep] = useState(false)
  const [localUpload, setLocalUpload] = useState(false)
  const [webSearch, setWebSearch] = useState(false)
  const [file, setFile] = useState<File | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const fileRef = useRef<HTMLInputElement>(null)
  const endRef = useRef<HTMLDivElement>(null)

  useEffect(() => { localStorage.setItem('dbwhisper_session', sessionId) }, [sessionId])
  useEffect(() => { endRef.current?.scrollIntoView({ behavior: 'smooth', block: 'end' }) }, [messages, loading])
  useEffect(() => { setModel(settings.default_model); setTopK(settings.top_k) }, [settings.default_model, settings.top_k])

  const newSession = () => {
    const id = createSessionId()
    setSessionId(id)
    setMessages([])
    setError('')
  }

  const send = async () => {
    const question = input.trim() || (file ? '请阅读并总结我上传的文档内容。' : '')
    if (!question || loading) return
    if (!settings.llm_configured) { setError('请先在「系统设置」中配置大模型 API。'); return }
    const userMessage: ChatMessage = { role: 'user', content: question }
    setMessages(prev => [...prev, userMessage])
    setInput('')
    setLoading(true)
    setError('')
    try {
      const data = new FormData()
      data.append('session_id', sessionId)
      data.append('message', question)
      data.append('model', model || settings.default_model)
      data.append('top_k', String(topK))
      data.append('deep', String(deep))
      data.append('local_upload', String(localUpload || Boolean(file)))
      data.append('enable_web_search', String(webSearch && settings.search_configured))
      if (file) data.append('file', file)
      const response = await uploadFile<ChatResponse>('/api/chat', data)
      setMessages(prev => [...prev, {
        role: 'assistant', content: response.answer,
        sources: response.sources, thinking: response.thinking,
        mode: response.mode === 'refused' ? 'refused' : response.deep ? 'deep' : response.local_upload ? 'local' : 'rag',
      }])
      setFile(null)
      if (fileRef.current) fileRef.current.value = ''
    } catch (err) {
      setError(err instanceof Error ? err.message : '问答请求失败')
    } finally { setLoading(false) }
  }

  return (
    <div className="chat-layout page-enter">
      <section className="chat-main panel">
        <div className="panel-header chat-header">
          <div>
            <span className="eyebrow"><BookOpen size={13} /> KNOWLEDGE Q&A</span>
            <h2>基于知识库，回答有出处</h2>
          </div>
          <button className="button ghost" onClick={newSession}><History size={15} />新会话</button>
        </div>

        <div className="messages">
          {messages.length === 0 && (
            <div className="chat-welcome">
              <div className="welcome-mark"><MessageSquare size={28} /></div>
              <h3>今天想解决什么数据库问题？</h3>
              <p>{settings.strict_grounding ? '我会严格按知识库片段回答并标注 [资料N]，资料里没有的就说不知道，不凭通用知识补全。' : '我会先检索知识库，再结合检索到的内容回答。回答下方会列出引用来源。'}</p>
              <div className="prompt-suggestions">
                {['MySQL 的全表扫描一定是性能问题吗？', 'OceanBase 执行计划中的 TABLE GET 是什么？', '如何优化分页深翻页查询？'].map(text => (
                  <button key={text} onClick={() => setInput(text)}>{text}<span>↗</span></button>
                ))}
              </div>
            </div>
          )}
          {messages.map((message, index) => (
            <div key={index} className={`message-row ${message.role}`}>
              <div className={`avatar ${message.role}`}>{message.role === 'user' ? <User size={17} /> : <Sparkles size={17} />}</div>
              <div className="message-content">
                <div className="message-meta">
                  <strong>{message.role === 'user' ? '你' : 'DBWhisper AI'}</strong>
                  {message.mode && <span>{message.mode === 'refused' ? '未找到依据' : message.mode === 'deep' ? '深度思考' : message.mode === 'local' ? '本地检索' : '知识库问答'}</span>}
                  {settings.strict_grounding && message.role === 'assistant' && <span className="strict-badge"><ShieldCheck size={12} />严格依据知识库</span>}
                </div>
                <div className="markdown-body"><ReactMarkdown remarkPlugins={[remarkGfm]}>{message.content}</ReactMarkdown></div>
                {message.mode === 'refused' && <div className="refused-hint">本次回答没有可用的知识片段作为依据，因此未做推测性回答。可到「知识库 → 检索验证」先看命中情况。</div>}
                {message.thinking && <details className="thinking-block"><summary><ChevronDown size={14} />查看思考过程</summary><pre>{message.thinking}</pre></details>}
                {message.sources && message.sources.length > 0 && (
                  <div className="sources-block"><div className="sources-title">引用来源 · {message.sources.length}</div><div className="source-grid">{message.sources.map((source, i) => <SourceCard key={i} source={source} index={i} />)}</div></div>
                )}
              </div>
            </div>
          ))}
          {loading && <div className="message-row assistant"><div className="avatar assistant"><Sparkles size={17} /></div><div className="thinking-dots"><i /><i /><i /><span>{deep ? '正在深入检索与思考…' : '正在检索知识库…'}</span></div></div>}
          <div ref={endRef} />
        </div>

        <div className="chat-composer">
          {file && <div className="attached-file"><FileUp size={14} /><span>{file.name}</span><button onClick={() => { setFile(null); if (fileRef.current) fileRef.current.value = '' }}><X size={14} /></button></div>}
          {error && <div className="inline-error">{error}</div>}
          <textarea value={input} onChange={e => setInput(e.target.value)} onKeyDown={e => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); send() } }} placeholder="输入你的问题，Enter 发送，Shift + Enter 换行…" rows={3} />
          <div className="composer-bottom">
            <div className="composer-tools">
              <input ref={fileRef} type="file" hidden accept=".pdf,.docx,.doc,.txt,.md,.markdown,.html,.htm,.json,.csv,.xlsx" onChange={e => setFile(e.target.files?.[0] || null)} />
              <button className="icon-text-button" title="上传文档，仅在当前会话检索" onClick={() => fileRef.current?.click()}><FileUp size={16} />附件</button>
              <button className={`toggle-chip ${localUpload ? 'active' : ''}`} onClick={() => setLocalUpload(!localUpload)}>本地检索</button>
              <button className={`toggle-chip ${deep ? 'active' : ''}`} onClick={() => setDeep(!deep)}>深度思考</button>
            </div>
            <button className="send-button" disabled={loading || (!input.trim() && !file)} onClick={send} aria-label="发送">{loading ? <LoaderCircle className="spin" size={18} /> : <Send size={18} />}</button>
          </div>
        </div>
      </section>

      <aside className="chat-sidebar panel">
        <div className="side-section-title"><Settings2 size={16} />本次问答</div>
        <label className="field-label">模型<select value={model} onChange={e => setModel(e.target.value)}><option value={settings.default_model}>{defaultModel(settings)}</option>{settings.model_name !== settings.default_model && <option value={settings.model_name}>{settings.model_name}</option>}</select></label>
        <label className="field-label">检索数量 Top K<input type="number" min={1} max={20} value={topK} onChange={e => setTopK(Number(e.target.value))} /></label>
        <input className="range" type="range" min={1} max={20} value={topK} onChange={e => setTopK(Number(e.target.value))} />
        <div className="side-divider" />
        <label className={`switch-row ${!settings.search_configured ? 'disabled' : ''}`}>
          <span><Globe2 size={16} /><span>联网搜索<small>{settings.search_configured ? '补充最新网络资料' : '请先在设置中配置'}</small></span></span>
          <input type="checkbox" disabled={!settings.search_configured} checked={webSearch} onChange={e => setWebSearch(e.target.checked)} />
        </label>
        <div className="side-note"><strong>检索方式</strong><p>默认从已上传的知识库中检索。上传附件后，会优先在本次附件中查找答案。</p></div>
        <div className="side-note muted"><strong>隐私提示</strong><p>知识文档和对话仅保存在本地。启用联网搜索时，问题会发送至搜索服务。</p></div>
      </aside>
    </div>
  )
}
