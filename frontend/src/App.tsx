import { useEffect, useState } from 'react'
import { BookOpen, ChevronRight, Database, FolderOpen, KeyRound, MessageSquareText, ScanSearch, Settings2, Sparkles } from 'lucide-react'
import { api } from './api'
import type { Settings } from './types'
import ChatPanel from './components/ChatPanel'
import KnowledgePanel from './components/KnowledgePanel'
import SQLLab from './components/SQLLab'
import SettingsPanel from './components/SettingsPanel'

type Page = 'chat' | 'knowledge' | 'sql' | 'settings'
const pages = [
  { id: 'chat' as Page, label: '知识库问答', hint: '基于文档，有据回答', icon: MessageSquareText },
  { id: 'knowledge' as Page, label: '知识库管理', hint: '上传与管理领域文档', icon: FolderOpen },
  { id: 'sql' as Page, label: 'SQL 智能分析', hint: '执行计划可视化诊断', icon: ScanSearch },
  { id: 'settings' as Page, label: '系统设置', hint: '模型与 RAG 参数配置', icon: Settings2 },
]
const fallback: Settings = {
  llm_provider: 'openai', api_key: '', base_url: 'https://api.openai.com/v1', model_name: 'gpt-4o',
  embedding_provider: 'local', local_model_dir: './models/bge-small-zh-v1.5',
  embedding_api_key: '', embedding_base_url: '', embedding_model: 'text-embedding-3-small', azure_api_version: '2024-02-01', azure_deployment: '', azure_embedding_deployment: '',
  vector_db: 'dameng', persist_dir: './data/chroma', dameng_host: '127.0.0.1', dameng_port: 5236, dameng_user: 'SYSDBA', dameng_password: '',
  dameng_schema: 'SYSDBA', dameng_table: 'DBWHISPER_KNOWLEDGE', dameng_vector_index: false,
  chunk_size: 1000, chunk_overlap: 200, chunk_strategy: 'recursive', strict_grounding: true, min_relevance: 0.45, top_k: 4, fetch_k: 20, score_threshold: 0, enable_rerank: false, rerank_top_n: 4,
  default_model: 'gpt-4o', deep_think_model: 'gpt-4o', max_history: 10, timeout: 120, max_retries: 3, embedding_batch_size: 32, default_dialect: 'mysql',
  enable_web_search: false, search_provider: 'tavily', search_api_key: '', search_top_n: 5, search_timeout: 10,
  custom_system_prompt: '', output_language: '中文', analysis_detail: '详细', llm_configured: false, search_configured: false, has_api_key: false, has_embedding_key: false, has_search_key: false, has_dameng_password: false,
}

export default function App() {
  const [page, setPage] = useState<Page>('sql')
  const [settings, setSettings] = useState<Settings>(fallback)
  const [loaded, setLoaded] = useState(false)
  useEffect(() => { api<Settings>('/api/settings').then(setSettings).catch(() => undefined).finally(() => setLoaded(true)) }, [])
  const current = pages.find(item => item.id === page)!

  return (
    <div className="app-shell">
      <aside className="sidebar">
        <div className="brand"><div className="brand-mark"><Database size={21} strokeWidth={2.2} /><span /></div><div><strong>DBWhisper</strong><small>让数据库开口说话</small></div></div>
        <div className="menu-label">工作台</div>
        <nav className="main-nav">{pages.map(item => <button key={item.id} className={`nav-item ${page === item.id ? 'active' : ''}`} onClick={() => setPage(item.id)}><item.icon size={19} /><span>{item.label}</span>{page === item.id && <ChevronRight size={14} className="nav-arrow" />}</button>)}</nav>
        <div className="sidebar-feature"><span className="feature-icon"><Sparkles size={16} /></span><strong>从执行计划开始</strong><p>不需要连接数据库，粘贴 SQL 与计划即可获得诊断。</p><button onClick={() => setPage('sql')}>立即体验<ChevronRight size={13} /></button></div>
        <div className="sidebar-bottom"><div className="status-row"><span className={`status-dot ${settings.llm_configured ? 'online' : ''}`} /><span>{settings.llm_configured ? 'AI 服务已就绪' : 'AI 服务待配置'}</span>{!settings.llm_configured && <button onClick={() => setPage('settings')}><KeyRound size={13} /></button>}</div><div className="version">LangChain RAG · v1.0</div></div>
      </aside>
      <main className="main-shell">
        <header className="topbar"><div><h1>{current.label}</h1><span>{current.hint}</span></div><div className="topbar-right"><span className="local-badge"><span />本地安全运行</span><div className="top-avatar">DB</div></div></header>
        <div className={`content ${page === 'settings' ? 'settings-content' : ''}`}>
          {!loaded ? <div className="page-loading"><div className="loading-logo"><BookOpen size={24} /></div>正在准备工作台…</div> : <>
            {page === 'chat' && <ChatPanel settings={settings} />}
            {page === 'knowledge' && <KnowledgePanel />}
            {page === 'sql' && <SQLLab settings={settings} />}
            {page === 'settings' && <SettingsPanel onSaved={setSettings} />}
          </>}
        </div>
      </main>
    </div>
  )
}
