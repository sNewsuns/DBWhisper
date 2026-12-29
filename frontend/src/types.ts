export type Severity = 'critical' | 'high' | 'medium' | 'low' | 'info'
export type Dialect = 'mysql' | 'oceanbase_mysql' | 'oceanbase_oracle' | 'oracle' | 'postgresql' | 'dameng'

export interface Settings {
  llm_provider: 'openai' | 'azure'; api_key: string; base_url: string; model_name: string
  embedding_provider: 'local' | 'api'; local_model_dir: string
  embedding_api_key: string; embedding_base_url: string; embedding_model: string
  azure_api_version: string; azure_deployment: string; azure_embedding_deployment: string
  vector_db: 'dameng' | 'chroma' | 'faiss'; persist_dir: string
  dameng_host: string; dameng_port: number; dameng_user: string; dameng_password: string
  dameng_schema: string; dameng_table: string; dameng_vector_index: boolean
  chunk_size: number; chunk_overlap: number; chunk_strategy: 'recursive' | 'sentence' | 'heading' | 'fixed'
  strict_grounding: boolean; min_relevance: number
  top_k: number; fetch_k: number; score_threshold: number
  enable_rerank: boolean; rerank_top_n: number
  default_model: string; deep_think_model: string; max_history: number; timeout: number; max_retries: number
  embedding_batch_size: number; default_dialect: Dialect
  enable_web_search: boolean; search_provider: 'tavily' | 'serper' | 'bing'; search_api_key: string; search_top_n: number; search_timeout: number
  custom_system_prompt: string; output_language: string; analysis_detail: string
  llm_configured: boolean; search_configured: boolean; has_api_key: boolean; has_embedding_key: boolean; has_search_key: boolean; has_dameng_password: boolean
}

export interface Source { content: string; snippet?: string; metadata: Record<string, unknown>; score?: number }
export interface ChatMessage { role: 'user' | 'assistant'; content: string; sources?: Source[]; thinking?: string; mode?: string }
export interface ChatResponse { answer: string; sources: Source[]; session_id: string; thinking?: string; deep: boolean; local_upload: boolean; grounded?: boolean; mode?: 'strict' | 'balanced' | 'refused'; strict?: boolean; citations?: number[]; min_relevance?: number }

export interface PlanNode {
  id: string; parent_id?: string | null; depth: number; children: PlanNode[]
  operation: string; object_name?: string; table?: string; alias?: string
  access_type?: string; key?: string; possible_keys?: string[]
  rows?: number; filtered?: number; cost?: number; cost_display?: string
  time_ms?: number; actual_rows?: number; loops?: number; extra?: string
  filter?: string; access_predicate?: string; raw?: Record<string, unknown>
  severity: Severity; issues: string[]; explanation?: string; plain_explanation?: string
  status?: 'normal' | 'attention' | 'abnormal'; plain_reason?: string; plain_fix?: string
  warnings?: string[]; suggestions?: string[]; critical_path?: boolean
}

export interface PlanResult {
  dialect: Dialect; format: string; root: PlanNode; node_count: number
  total_cost?: number; total_time_ms?: number; has_actual: boolean; tables: string[]; critical_path: string[]
}

export interface Issue { id: string; node_id?: string; severity: Severity; issue_type: string; title: string; description: string; suggestions: string[] }
export interface DiagnosticQuery {
  id: string; title: string; purpose: string; sql: string; how_to_read: string
  related_issues: string[]; category: 'query' | 'action'; caution: string
  node_id?: string; step_title?: string; phase?: 'diagnose' | 'verify'; target?: string
}
/** 一个执行计划步骤指回原始 SQL 的哪一段，界面据此把那段高亮出来 */
export interface SqlLink { part: string; text: string; note: string }
export interface StepContext {
  node_id: string; operation: string; status: string; queries: DiagnosticQuery[]; ai_context: string
  // 把「查回来的结果」填进上下文后一键复制给旁边 AI 所需的背景材料
  step_title?: string; dialect_name?: string; original_sql?: string
  plan_text?: string; step_summary?: string; task_prompt?: string
  sql_facts?: string; abnormal_points?: string[]
  sql_links?: SqlLink[]; sql_link_text?: string
}
export interface DbaContext { dialect: Dialect; queries: DiagnosticQuery[]; ai_context: string; step_contexts?: Record<string, StepContext> }
export interface AnalysisResult {
  issues: Issue[]; severity_summary: Record<string, number>; report: string; optimized_sql?: string
  model_name: string; tokens_used?: number; web_sources: { title: string; url: string }[]; rule_based: boolean
  diagnostic_queries?: DiagnosticQuery[]; ai_context?: string
  step_contexts?: Record<string, StepContext>
}
export interface AnalysisResponse { analysis: AnalysisResult; plan?: PlanResult }
export interface SqlConnection { host: string; port: number; username: string; password: string; database: string; query_id?: string }
