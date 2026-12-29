"""DBWhisper 后端 API 入口：系统设置、知识库、问答与 SQL 执行计划分析。"""

import logging
import os
import time
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool

from .config import get_settings, public_settings, update_settings, reset_settings
from .schemas import Settings, ParseRequest, AnalyzeRequest, AnalysisResponse, DbaContextRequest
from .sql_engine import PlanParser, analyze_plan, fetch_explain, fill_plain_explanations, diagnose
from . import rag

app = FastAPI(title='DBWhisper API', version='1.0.0', description='LangChain 知识库与 SQL 执行计划智能分析')

# CORS 放行来源可配置：局域网/自定义端口部署时用 DBWHISPER_CORS_ORIGINS 逗号分隔覆盖。
# 生产环境（后端 8000 直接托管前端 dist）与接口同源，不依赖 CORS。
_DEFAULT_ORIGINS = ['http://localhost:5173', 'http://127.0.0.1:5173']
_cors_env = os.getenv('DBWHISPER_CORS_ORIGINS', '').strip()
_allowed_origins = [x.strip() for x in _cors_env.split(',') if x.strip()] if _cors_env else _DEFAULT_ORIGINS
app.add_middleware(CORSMiddleware, allow_origins=_allowed_origins, allow_credentials=True,
                   allow_methods=['*'], allow_headers=['*'])

# 访问日志：记录 method / path / status / 耗时，便于定位「哪个请求慢」。
# 写文件失败不影响请求（例如只读部署），日志降级为不落盘。
_access_log = logging.getLogger('dbwhisper.access')
_access_log.setLevel(logging.INFO)
try:
    _log_dir = Path(__file__).resolve().parent.parent / 'data' / 'logs'
    _log_dir.mkdir(parents=True, exist_ok=True)
    _handler = logging.FileHandler(_log_dir / 'access.log', encoding='utf-8')
    _handler.setFormatter(logging.Formatter('%(asctime)s %(message)s'))
    if not _access_log.handlers:
        _access_log.addHandler(_handler)
    _access_log.propagate = False
except OSError:
    pass


@app.middleware('http')
async def access_log_middleware(request: Request, call_next):
    started = time.perf_counter()
    try:
        response = await call_next(request)
        status = response.status_code
        return response
    except Exception:
        status = 500
        raise
    finally:
        elapsed = (time.perf_counter() - started) * 1000
        try:
            _access_log.info('%s %s %s %.1fms', request.method, request.url.path, status, elapsed)
        except Exception:
            pass

# 全局异常处理：ValueError 统一转 400，便于前端直接展示中文提示
@app.exception_handler(ValueError)
async def value_error_handler(_: Request, exc: ValueError):
    return JSONResponse(status_code=400, content={'detail': str(exc)})

@app.exception_handler(RequestValidationError)
async def validation_handler(_: Request, exc: RequestValidationError):
    return JSONResponse(status_code=422, content={'detail': '请求参数不完整或格式不正确', 'errors': exc.errors()})

@app.get('/health')
@app.get('/api/health')
def health():
    return {'status': 'ok', 'service': 'DBWhisper', 'version': '1.0.0'}

# 方言列表：dameng 为达梦 DM8/DM9，支持自动 EXPLAIN 获取
@app.get('/api/dialects')
def dialects():
    return {'dialects': [
        {'id': 'mysql', 'name': 'MySQL', 'auto_explain': True},
        {'id': 'oceanbase_mysql', 'name': 'OceanBase MySQL', 'auto_explain': True},
        {'id': 'oceanbase_oracle', 'name': 'OceanBase Oracle', 'auto_explain': False},
        {'id': 'oracle', 'name': 'Oracle', 'auto_explain': False},
        {'id': 'postgresql', 'name': 'PostgreSQL', 'auto_explain': True},
        {'id': 'dameng', 'name': '达梦 DM8', 'auto_explain': True},
    ]}

@app.get('/api/settings')
def read_settings():
    return public_settings()

@app.put('/api/settings')
def write_settings(settings: Settings):
    try:
        rag.reset_store()
        return public_settings(update_settings(settings.model_dump()))
    except ValueError as exc: raise HTTPException(400, str(exc)) from exc

@app.post('/api/settings/reset')
def settings_reset():
    rag.reset_store()
    return public_settings(reset_settings())

@app.post('/api/test-llm')
def test_llm():
    try:
        response = rag.create_llm().invoke('请只回复：连接成功')
        return {'message': f'模型连接成功：{response.content}'}
    except Exception as exc: raise HTTPException(400, f'模型连接失败：{exc}') from exc

@app.post('/api/test-search')
def test_search():
    try:
        results = rag.web_search('MySQL EXPLAIN', 1)
        return {'message': f'搜索服务连接成功，返回 {len(results)} 条结果'}
    except Exception as exc: raise HTTPException(400, f'搜索连接失败：{exc}') from exc

# 本地 Embedding 模型自检：返回模型文件状态、维度与当前生效的 Embedding 方式
@app.get('/api/embedding/info')
def embedding_info():
    from .embeddings import local_model_info
    return local_model_info()

# Embedding 连通性测试：本地模式做一次真实推理，外部模式调用 /embeddings
@app.post('/api/test-embedding')
def test_embedding():
    try:
        emb = rag.get_embeddings()
        vector = emb.embed_query('达梦数据库向量检索测试')
        return {'message': f'Embedding 正常，向量维度 {len(vector)}', 'dimension': len(vector),
                'provider': get_settings().embedding_provider}
    except Exception as exc: raise HTTPException(400, f'Embedding 测试失败：{exc}') from exc

# 达梦向量库连接测试：校验账号密码、V$VERSION 与知识表状态
@app.post('/api/test-dameng')
def test_dameng():
    try:
        return rag.DamengVectorStore.test_connection()
    except ValueError as exc: raise HTTPException(400, str(exc)) from exc
    except Exception as exc: raise HTTPException(400, f'达梦连接失败：{exc}') from exc

@app.post('/api/knowledge/upload')
async def knowledge_upload(file: UploadFile = File(...)):
    content = await file.read(100 * 1024 * 1024 + 1)
    if len(content) > 100 * 1024 * 1024: raise HTTPException(413, '单个文件不能超过 100 MB')
    try:
        # 文档解析 + 切片 + 向量化是 CPU/IO 重活，放线程池执行，避免阻塞事件循环
        return await run_in_threadpool(rag.upload_document, file.filename or 'document.txt', content)
    except ImportError as exc: raise HTTPException(400, f'缺少文档解析依赖：{exc.name}，请安装 requirements.txt') from exc
    except ValueError as exc: raise HTTPException(400, str(exc)) from exc
    except Exception as exc: raise HTTPException(500, f'文档索引失败：{exc}') from exc

@app.get('/api/knowledge/stats')
def knowledge_stats():
    return rag.knowledge_stats()

# ---- 知识库文档台账 / 版本维护 / 切片验证 ----

@app.get('/api/knowledge/documents')
def knowledge_documents(include_history: bool = False):
    """文档清单：文件名、版本、片段数、上传时间、策略，以及台账与向量库是否一致。"""
    return rag.documents_detail(include_history)


@app.delete('/api/knowledge/documents/{doc_id}')
def knowledge_delete_document(doc_id: str):
    try:
        return rag.delete_document(doc_id)
    except ValueError as exc: raise HTTPException(400, str(exc)) from exc


@app.post('/api/knowledge/documents/{doc_id}/restore')
def knowledge_restore_document(doc_id: str):
    """把某个历史版本重新置为当前版本（需要 data/uploads 下保留了原始副本）。"""
    try:
        return rag.restore_document(doc_id)
    except ValueError as exc: raise HTTPException(400, str(exc)) from exc


@app.get('/api/knowledge/chunks')
def knowledge_chunks(doc_id: str, limit: int = 20, offset: int = 0):
    """查看某文档的实际切片（页码/章节/长度/预览），用于人工核对切片是否合理。"""
    try:
        return rag.chunk_inspect(doc_id, max(1, min(100, limit)), max(0, offset))
    except ValueError as exc: raise HTTPException(400, str(exc)) from exc


@app.get('/api/knowledge/health')
def knowledge_health():
    """整库切片质量体检：断句率、噪声率、长度分布与可执行建议。"""
    return rag.knowledge_health()


@app.post('/api/knowledge/verify')
def knowledge_verify(request: dict):
    """检索验证：不调用大模型，直接看问题会命中哪些片段、分数是否达到严谨门槛。"""
    query = str(request.get('query') or '').strip()
    if not query: raise HTTPException(400, '请输入要验证的问题')
    try:
        return rag.verify_retrieval(query, int(request.get('top_k') or 5))
    except ValueError as exc: raise HTTPException(400, str(exc)) from exc


@app.post('/api/knowledge/chunk-preview')
async def knowledge_chunk_preview(file: UploadFile = File(...), strategies: str = Form('')):
    """上传前对比多种切片策略：同一份文本给出每种策略的片段数、断句率、长度分布与样例。"""
    content = await file.read(100 * 1024 * 1024 + 1)
    if len(content) > 100 * 1024 * 1024: raise HTTPException(413, '单个文件不能超过 100 MB')
    wanted = [s.strip() for s in strategies.split(',') if s.strip()] or None
    try:
        # 切片预览要跑多套策略的文本切分，同样交给线程池
        return await run_in_threadpool(rag.chunk_preview, file.filename or 'document.txt', content, wanted)
    except ValueError as exc: raise HTTPException(400, str(exc)) from exc
    except Exception as exc: raise HTTPException(400, f'切片预览失败：{exc}') from exc


@app.delete('/api/knowledge')
def knowledge_clear():
    return rag.clear_knowledge()

@app.post('/api/chat')
async def chat_endpoint(
    session_id: str = Form(...), message: str = Form(''), model: str = Form(''),
    top_k: int = Form(4), deep: bool = Form(False), local_upload: bool = Form(False),
    enable_web_search: bool = Form(False), file: UploadFile | None = File(None),
):
    if not message.strip() and not file: raise HTTPException(400, '请输入问题或上传附件')
    content = None; filename = None
    if file:
        content = await file.read(100 * 1024 * 1024 + 1)
        if len(content) > 100 * 1024 * 1024: raise HTTPException(413, '附件不能超过 100 MB')
        filename = file.filename
    try:
        # 问答链路含 Embedding 推理、向量检索与最长可达两分钟的大模型调用，
        # 若直接在 async 路由里同步执行会卡死整个事件循环（连健康检查都排不上队）。
        return await run_in_threadpool(
            rag.chat, session_id, message, model or get_settings().default_model,
            max(1, min(20, top_k)), deep, local_upload, enable_web_search, filename, content)
    except ValueError as exc: raise HTTPException(400, str(exc)) from exc
    except Exception as exc: raise HTTPException(500, f'问答失败：{exc}') from exc

@app.post('/api/sql/parse')
def sql_parse(request: ParseRequest):
    try: return fill_plain_explanations(PlanParser(request.dialect).parse(request.plan_text, request.sql))
    except ValueError as exc: raise HTTPException(400, str(exc)) from exc
    except Exception as exc: raise HTTPException(400, f'执行计划解析失败：{exc}') from exc

@app.post('/api/sql/analyze', response_model=AnalysisResponse)
def sql_analyze(request: AnalyzeRequest):
    try:
        plan = request.plan_data
        if plan is None:
            text = request.plan_text
            if request.explain_mode == 'auto':
                if not request.connection: raise ValueError('自动获取模式需要数据库连接信息')
                text = fetch_explain(request.dialect, request.sql, request.connection)
            plan = PlanParser(request.dialect).parse(text, request.sql)
        analysis = analyze_plan(plan, request.sql, request.model, request.analysis_detail,
            request.output_language, request.custom_prompt, request.enable_web_search, request.plan_text)
        return AnalysisResponse(analysis=analysis, plan=plan)
    except ValueError as exc: raise HTTPException(400, str(exc)) from exc
    except HTTPException: raise
    except Exception as exc: raise HTTPException(500, f'SQL 分析失败：{exc}') from exc

@app.post('/api/sql/dba-context')
def sql_dba_context(request: DbaContextRequest):
    """仅解析计划后也能取到「排查 SQL + 交给 AI 的上下文包」，纯本地规则，不调大模型。"""
    try:
        from .dba_sql import build_diagnostic_queries, build_ai_context, build_step_contexts
        plan = request.plan_data
        issues = diagnose(plan, request.sql)   # diagnose 幂等，会重新填好每步结论
        queries = build_diagnostic_queries(plan, issues, request.sql)
        return {'dialect': plan.dialect, 'queries': queries,
                'ai_context': build_ai_context(plan, issues, request.sql, queries, request.plan_text),
                'step_contexts': build_step_contexts(plan, issues, request.sql, request.plan_text)}
    except ValueError as exc: raise HTTPException(400, str(exc)) from exc
    except Exception as exc: raise HTTPException(500, f'生成排查上下文失败：{exc}') from exc

frontend_dist = Path(__file__).resolve().parent.parent / 'frontend' / 'dist'
if frontend_dist.exists():
    app.mount('/', StaticFiles(directory=frontend_dist, html=True), name='frontend')

if __name__ == '__main__':
    import uvicorn
    uvicorn.run('backend.main:app', host='0.0.0.0', port=8000, reload=True)
