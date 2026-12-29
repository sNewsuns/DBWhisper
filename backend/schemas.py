from typing import Literal, Optional
from pydantic import BaseModel, Field

Dialect = Literal['mysql', 'oceanbase_mysql', 'oceanbase_oracle', 'oracle', 'postgresql', 'dameng']
Severity = Literal['critical', 'high', 'medium', 'low', 'info']

class Settings(BaseModel):
    llm_provider: Literal['openai', 'azure'] = 'openai'
    api_key: str = ''
    base_url: str = 'https://api.openai.com/v1'
    model_name: str = 'gpt-4o'
    # Embedding 来源：local=项目内置离线 ONNX 模型（默认），api=外部 OpenAI 兼容接口
    embedding_provider: Literal['local', 'api'] = 'local'
    # 本地 ONNX 模型目录（相对路径以项目根目录为基准）
    local_model_dir: str = './models/bge-small-zh-v1.5'
    embedding_api_key: str = ''
    embedding_base_url: str = ''
    embedding_model: str = 'text-embedding-3-small'
    azure_api_version: str = '2024-02-01'
    azure_deployment: str = ''
    azure_embedding_deployment: str = ''
    # 向量存储：dameng=达梦 DM9 原生 VECTOR，chroma/faiss=本地文件存储
    vector_db: Literal['dameng', 'chroma', 'faiss'] = 'dameng'
    persist_dir: str = './data/chroma'
    # 达梦 DM9 向量库连接参数（VECTOR 类型与 VECTOR_DISTANCE 需 DM9 及以上）
    dameng_host: str = '127.0.0.1'
    dameng_port: int = 5236
    dameng_user: str = 'SYSDBA'
    dameng_password: str = ''
    dameng_schema: str = 'SYSDBA'
    dameng_table: str = 'DBWHISPER_KNOWLEDGE'
    dameng_vector_index: bool = False
    chunk_size: int = Field(1000, ge=100, le=8000)
    chunk_overlap: int = Field(200, ge=0, le=2000)
    # 切片策略：recursive=递归字符，sentence=整句聚合，heading=章节感知，fixed=固定滑窗
    chunk_strategy: Literal['recursive', 'sentence', 'heading', 'fixed'] = 'recursive'
    # 严谨问答：只允许依据检索片段作答，无依据必须拒答；min_relevance 为最低相关度门槛
    strict_grounding: bool = True
    min_relevance: float = Field(0.45, ge=0, le=1)
    top_k: int = Field(4, ge=1, le=20)
    fetch_k: int = Field(20, ge=4, le=100)
    score_threshold: float = Field(0, ge=0, le=1)
    enable_rerank: bool = False
    rerank_top_n: int = Field(4, ge=1, le=20)
    default_model: str = 'gpt-4o'
    deep_think_model: str = 'gpt-4o'
    max_history: int = Field(10, ge=1, le=50)
    timeout: int = Field(120, ge=10, le=600)
    max_retries: int = Field(3, ge=0, le=10)
    embedding_batch_size: int = Field(32, ge=1, le=256)
    default_dialect: Dialect = 'mysql'
    enable_web_search: bool = False
    search_provider: Literal['tavily', 'serper', 'bing'] = 'tavily'
    search_api_key: str = ''
    search_top_n: int = Field(5, ge=1, le=20)
    search_timeout: int = Field(10, ge=1, le=60)
    custom_system_prompt: str = ''
    output_language: str = '中文'
    analysis_detail: str = '详细'

class PlanNode(BaseModel):
    id: str
    parent_id: Optional[str] = None
    depth: int = 0
    children: list['PlanNode'] = []
    operation: str
    object_name: Optional[str] = None
    table: Optional[str] = None
    alias: Optional[str] = None
    access_type: Optional[str] = None
    key: Optional[str] = None
    possible_keys: Optional[list[str]] = None
    rows: Optional[int] = None
    filtered: Optional[float] = None
    cost: Optional[float] = None
    cost_display: Optional[str] = None
    time_ms: Optional[float] = None
    actual_rows: Optional[int] = None
    loops: Optional[int] = None
    extra: Optional[str] = None
    filter: Optional[str] = None
    access_predicate: Optional[str] = None
    raw: Optional[dict] = None
    severity: Severity = 'info'
    issues: list[str] = []
    explanation: Optional[str] = None
    # 面向新手的一句话大白话说明（不用专业术语），前端默认展示这一句
    plain_explanation: Optional[str] = None
    # 步骤体检结论：normal 正常 / attention 要留意 / abnormal 异常，要改
    status: str = 'normal'
    plain_reason: Optional[str] = None   # 为什么异常（大白话）
    plain_fix: Optional[str] = None      # 怎么改（大白话）
    warnings: list[str] = []
    suggestions: list[str] = []
    critical_path: bool = False

class PlanResult(BaseModel):
    dialect: Dialect
    format: str = 'text'
    root: PlanNode
    node_count: int
    total_cost: Optional[float] = None
    total_time_ms: Optional[float] = None
    has_actual: bool = False
    tables: list[str] = []
    critical_path: list[str] = []

class Issue(BaseModel):
    id: str
    node_id: Optional[str] = None
    severity: Severity
    issue_type: str
    title: str
    description: str
    suggestions: list[str] = []

class DiagnosticQuery(BaseModel):
    """一条可拿到数据库里执行的排查 SQL（DBA 侧取证用，默认只读）。"""
    id: str
    title: str
    purpose: str = ''            # 为什么要查这条，对应计划的哪个疑点
    sql: str
    how_to_read: str = ''        # 结果怎么看的判据，供用户和 AI 共同理解
    related_issues: list[str] = []
    category: str = 'query'      # query=只读排查；action=需 DBA 确认后才能执行
    caution: str = ''
    node_id: str = ''             # 归属的执行计划步骤（点击该步时展示）
    step_title: str = ''          # 步骤标题，如「第 6 步 CSCN2」
    phase: str = 'diagnose'       # diagnose=排查取证；verify=改完后的验证步骤
    target: str = ''              # 这条 SQL 针对的是哪一步的哪个异常点

class SqlLink(BaseModel):
    """一个执行计划步骤对应到原始 SQL 的哪一段（用来在界面上高亮指给用户看）。"""
    part: str = ''      # 子句中文名，如「WHERE 过滤条件」
    text: str = ''      # 原始 SQL 里那一段的原文，前端据此定位并高亮
    note: str = ''      # 大白话：这一步在干这一段的什么活


class StepContext(BaseModel):
    """单个步骤的「查询/验证清单 + 交给 AI 的上下文包」，点击步骤时展示。"""
    node_id: str
    operation: str = ''
    status: str = 'normal'
    queries: list[DiagnosticQuery] = []
    ai_context: str = ''
    # 下面几项供前端把「数据库里查回来的结果」填进上下文后一键复制给旁边的 AI：
    # 任务口径 + 原始 SQL + 执行计划原文 + 这一步结论，四者缺一不可，AI 才不会脱离计划瞎分析
    step_title: str = ''
    dialect_name: str = ''
    original_sql: str = ''
    plan_text: str = ''
    step_summary: str = ''
    task_prompt: str = ''
    sql_facts: str = ''           # 从原始 SQL 识别到的表/列/条件，说明排查 SQL 是依据什么生成的
    abnormal_points: list[str] = []   # 这一步命中的异常点（先判断异常，再给针对性查询）
    # 这一步对应原始 SQL 的哪几段：界面高亮用 sql_links，发给 AI 的说明用 sql_link_text
    sql_links: list[SqlLink] = []
    sql_link_text: str = ''

class AnalysisResult(BaseModel):
    issues: list[Issue] = []
    severity_summary: dict[str, int] = {}
    report: str
    optimized_sql: Optional[str] = None
    model_name: str
    tokens_used: Optional[int] = None
    web_sources: list[dict] = []
    rule_based: bool = True
    # 排查 SQL 清单与«交给旁边 AI 的完整上下文包»，两者同源，避免 AI 没背景瞎分析
    diagnostic_queries: list[DiagnosticQuery] = []
    ai_context: str = ''
    step_contexts: dict[str, StepContext] = {}   # key 为 node_id

class SqlConnection(BaseModel):
    host: str = '127.0.0.1'
    port: int = 3306
    username: str = ''
    password: str = ''
    database: str = ''
    query_id: Optional[str] = None

class ParseRequest(BaseModel):
    dialect: Dialect
    plan_text: str
    plan_format: str = 'text'
    sql: str = ''

class AnalyzeRequest(BaseModel):
    dialect: Dialect
    explain_mode: Literal['text', 'auto'] = 'text'
    sql: str
    plan_text: str = ''
    plan_format: str = 'text'
    plan_data: Optional[PlanResult] = None
    connection: Optional[SqlConnection] = None
    model: Optional[str] = None
    analysis_detail: str = '详细'
    output_language: str = '中文'
    enable_web_search: bool = False
    custom_prompt: str = ''

class AnalysisResponse(BaseModel):
    analysis: AnalysisResult
    plan: Optional[PlanResult] = None

class DbaContextRequest(BaseModel):
    """仅解析计划后也能单独取排查 SQL 与 AI 上下文，不经过大模型。"""
    dialect: Dialect
    sql: str = ''
    plan_text: str = ''
    plan_data: PlanResult
