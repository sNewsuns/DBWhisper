# DBWhisper

基于 FastAPI + React + LangChain 的数据库知识与 SQL 执行计划分析工作台，包含两大核心模块：

- **LangChain 知识库**：多格式文档上传；Embedding 默认使用**项目内置离线中文模型**（BGE-small-zh-v1.5 ONNX，零 API Key）；向量存储可选**达梦 DM9 原生 VECTOR 向量表**、本地 Chroma 或本地 FAISS；支持语义检索问答、深度检索、联网搜索、同会话历史记忆、附件临时问答。
- **SQL 智能分析**：支持 MySQL、OceanBase MySQL、OceanBase Oracle、Oracle、PostgreSQL、达梦 DM8/DM9 的执行计划解析与可视化，内置规则诊断，可在未配置大模型 Key 时离线使用；配置大模型后可生成完整分析报告与优化 SQL。

## 目录结构

```
DBWhisper/
├── backend/                 # FastAPI 后端
│   ├── main.py              # 应用入口与全部 HTTP 路由
│   ├── config.py            # 配置读写（backend/settings.json / 环境变量）
│   ├── schemas.py           # Pydantic 数据模型（含 PlanNode / StepContext / SqlLink）
│   ├── rag.py               # 文档解析、向量库路由、知识库问答、联网搜索
│   ├── embeddings.py        # 项目内置本地 ONNX Embedding（纯 Python WordPiece 分词 + onnxruntime）
│   ├── dameng_vector.py     # 达梦 DM9 原生 VECTOR 向量存储适配（dmPython）
│   ├── knowledge_registry.py # 文档台账与版本维护（data/documents.json）
│   ├── sql_engine.py        # 多数据库执行计划解析、连接取计划、规则诊断、AI 报告
│   ├── sql_facts.py         # 从原始 SQL 提取表/列/WHERE 等真实对象，并切分各子句原文
│   ├── sql_link.py          # 把执行计划每一步指回原始 SQL 的对应片段
│   ├── dba_sql.py           # 按异常点生成针对性取证 SQL 与交给 AI 的上下文包
│   └── settings.json        # 运行时配置（首次在页面保存设置后生成，已被 git 忽略）
├── models/                  # 本地 Embedding 模型（随项目分发，离线可用）
│   └── bge-small-zh-v1.5/   # BAAI/bge-small-zh-v1.5 ONNX INT8 + 分词配置，512 维
├── frontend/                # React 19 + Vite 6 + TypeScript 前端
│   ├── src/components/      # 页面组件（SQLLab / PlanGraph / AnalysisPanel / KnowledgePanel / ChatPanel / SettingsPanel）
│   ├── src/types.ts         # 与后端 schemas 同步的前端类型
│   ├── src/styles.css       # 全局样式（含步骤说明、SQL 指向高亮、步骤级查询卡片）
│   ├── dist/                # 前端生产构建产物（由后端直接托管）
│   └── package.json
├── data/                    # 运行时数据（向量库、上传文件，已忽略）
│   ├── chroma/              # Chroma 持久化目录（vector_db=chroma 时）
│   ├── uploads/             # 上传文档副本（版本回滚的数据来源）
│   └── documents.json       # 文档台账与版本历史
├── .venv/                   # Python 虚拟环境
├── requirements.txt         # 后端依赖
├── start-dev.ps1            # Windows 一键启动脚本
└── README.md
```

## 环境要求

- Windows + PowerShell 5.1 及以上
- Python 3.14（当前虚拟环境基于此版本）
- Node.js 20+（当前使用 v26.15.1，npm 11）
- 前端统一使用 npm（仓库锁定 `frontend/package-lock.json`，CI 亦使用 `npm ci`）

## 首次安装（换机或重装时）

```powershell
cd D:\DBWhisper

# 1. 后端虚拟环境与依赖
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

# 2. 前端依赖
cd frontend
npm install
cd ..
```

## 启动

### 一键启动

```powershell
cd D:\DBWhisper
.\start-dev.ps1              # 开发模式：后端带 --reload
.\start-dev.ps1 -Stable      # 稳定模式：后端不带 --reload，改 .py 后手动重启
```

脚本会分别打开后端与前端两个 PowerShell 窗口，并自动打开浏览器。日常联调建议用 `-Stable`，避免 reload 旧 worker 延迟退出造成误判；前端统一走 `npm run dev`。

### 手动启动

```powershell
# 终端 1：后端（http://127.0.0.1:8000）
cd D:\DBWhisper
.\.venv\Scripts\python.exe -m uvicorn backend.main:app --reload --host 0.0.0.0 --port 8000

# 终端 2：前端（http://127.0.0.1:5173）
cd D:\DBWhisper\frontend
npm run dev
```

### 访问地址

| 地址 | 说明 |
| --- | --- |
| http://127.0.0.1:5173 | 前端开发页面 |
| http://127.0.0.1:8000 | 后端服务，同时托管 `frontend/dist` 生产构建，可直接访问 |
| http://127.0.0.1:8000/docs | FastAPI 自动生成的接口文档 |

> 后端带 `--reload` 时会自动加载 Python 改动；若按稳定模式（不带 `--reload`，绑定 `127.0.0.1`）运行，**改过后端 .py 文件后必须显式重启后端进程**，否则接口仍是旧代码。前端由 Vite 热更新，改 `.tsx` / `.css` 一般无需重启。当前开发端口固定为 8000（后端）与 5173（前端）。

## 配置说明

所有配置可在页面「系统设置」中修改并保存，保存后写入 `backend/settings.json`。也可用环境变量提供默认值：

| 环境变量 | 对应配置 |
| --- | --- |
| `OPENAI_API_KEY` | 大模型 / Embedding API Key |
| `OPENAI_BASE_URL` | 大模型 / Embedding 接口地址 |
| `SEARCH_API_KEY` | 联网搜索 API Key（Tavily / Serper / Bing） |
| `DAMENG_PASSWORD` | 达梦向量库密码 |
| `DBWHISPER_CORS_ORIGINS` | 允许访问接口的来源，逗号分隔；默认 `http://localhost:5173,http://127.0.0.1:5173`。局域网访问前端时把实际 origin 加进来 |

主要配置项：

- **大模型**：供应商（OpenAI / Azure）、`api_key`、`base_url`、默认模型、深度思考模型、超时与重试。
- **Embedding**：`embedding_provider` 可选 `local`（默认，项目内置 `models/bge-small-zh-v1.5` 离线模型，512 维，无需 Key）或 `api`（外部 OpenAI 兼容接口，保留原有独立 Key / 地址 / 模型配置）。
- **知识库 / 向量存储**：`vector_db` 可选 `dameng`（达梦 DM9 原生 VECTOR 向量表，默认）、`chroma` 或 `faiss`（本地文件存储，目录 `./data/chroma`）。达梦连接参数：`dameng_host`、`dameng_port`（默认 5236）、`dameng_user`、`dameng_password`、`dameng_schema`、`dameng_table`、`dameng_vector_index`（是否建 HNSW 向量索引，默认关闭走精确检索）。另有切片大小与重叠、Top-K、召回数、分数阈值、可选重排。
- **切片与严谨问答**：`chunk_strategy`（recursive / sentence / heading / fixed）、`chunk_size` / `chunk_overlap`、`strict_grounding`（默认开启）、`min_relevance`（默认 0.45，另有「相对最佳命中 75%」门槛）。
- **SQL 分析**：默认方言、分析详细程度、输出语言、自定义 Prompt。
- **联网搜索**：供应商、Key、返回条数、超时。

> 说明：SQL 执行计划解析和规则诊断不依赖任何 API Key，开箱即可演示；知识库问答与 AI 深度分析需要配置大模型 Key。Embedding 已内置本地模型，无需再为知识库单独申请 Embedding Key。
>
> 安全提示：`backend/settings.json` 含 API Key 与达梦密码，已被 `.gitignore` 排除，保存时会尝试收紧为仅当前用户可读写（Windows 上受文件系统限制，属 best-effort）。建议生产/共享环境改用上表环境变量注入，并限制 8000 端口的访问来源。

## 开发与自检

```powershell
# 后端规则回归测试（只需 pydantic，不连库、不调大模型）
cd D:\DBWhisper
.\.venv\Scripts\python.exe -m unittest discover -s tests -t . -v

# 前端类型检查 + 构建
cd frontend; npm run build
```

- `tests/` 覆盖 `sql_facts`（原始 SQL 结构化）、`sql_link`（步骤 ↔ SQL 片段指向）、`sql_engine`（解析/体检/诊断幂等）、`dba_sql`（针对性排查 SQL、正常步不铺查询、无占位符）。这些规则代码改动频繁，加新规则时建议同步补用例。
- `.github/workflows/ci.yml` 在 push / PR 时自动跑上述后端测试与前端构建。
- 后端请求日志落在 `data/logs/access.log`（method / path / status / 耗时），排查慢请求时可直接查看；写日志失败不影响接口。
- 上传、切片预览、问答等重活通过线程池执行，不会阻塞事件循环；会话历史在内存中带 7 天 TTL 与 500 会话上限，重启后清空。

## 功能与使用

### 1. 知识库

1. 在「设置」中填好大模型 API Key；Embedding 默认走项目内置本地模型；向量库默认达梦 DM9，填入密码并点「测试达梦连接」即可，也可切到本地 Chroma / FAISS。
2. 在「知识库」上传 PDF、DOCX、TXT、Markdown、HTML、CSV、XLSX、JSON、SQL、LOG 等文档，后端解析后切片、本地向量化并写入所选向量库。
3. 在「问答」中提问，可切换深度检索、本地附件临时问答（内存检索，不写库）、联网搜索和模型。默认开启**严谨依据模式**：只按检索片段作答、逐句标注 `[资料N]`，无依据直接拒答。
4. 支持查看命中片段与来源、清空知识库；相同内容的文件按哈希去重。

**文档清单与版本维护渠道**

- 「知识库 → 已索引文档与版本」列出文件名、版本、片段数、切片策略、上传时间，并标注台账与向量库是否一致；可单文档删除、查看前若干切片（页码/章节/长度/预览），历史版本可回滚。
- 版本号从文件名自动解析：`V1.2` / `v2` / `Ver3.1` / `第2版` / `(2024版)`。同一文档名上传不同内容时，**旧版本片段自动从向量库下线**，台账保留历史记录（`data/documents.json`，纯文本，可直接纳入 git / 备份 / 人工核对）。
- 上传副本保存在 `data/uploads/<hash前16位><扩展名>`，是回滚版本的数据来源；清空知识库会同时清空台账。

**切片策略与知识库验证**

- 设置页「RAG 检索策略」可选四种切片方式：`recursive` 递归字符（默认，紧凑）、`heading` 章节感知（页码/章节可追溯性最好）、`sentence` 整句聚合、`fixed` 固定滑窗（对照用）。切换后需要重新上传文档才生效。
- 上传前会做文本清洗：剔除跨页重复页眉、目录点线、孤立页码；每个片段写入 `page` / `section` / `strategy` / `char_count` / `version` / `doc_id` 元数据，回答时可精确定位出处。
- 「知识库 → 知识库体检与验证」提供：整库断句率、噪声率、页码覆盖、长度分布与优化建议；输入问题可先做**检索验证**（不调用大模型，直接看命中片段与相关度分数）；选一份文件可对比四种切片策略的实测指标。

**达梦向量表结构**（自动创建，首次写入时生成）：

```sql
CREATE TABLE "SYSDBA"."DBWHISPER_KNOWLEDGE" (
  "ID" VARCHAR(128) NOT NULL PRIMARY KEY,
  "CONTENT" CLOB,
  "METADATA" CLOB,
  "EMB" VECTOR(512, FLOAT32)   -- 与本地 BGE-small-zh 输出维度一致
);
-- 检索：余弦距离排序，相似度 = 1 - VECTOR_DISTANCE(...)
SELECT "ID", "CONTENT", 1 - VECTOR_DISTANCE("EMB", TO_VECTOR(?, 512, FLOAT32), COSINE) AS "SIM"
FROM "SYSDBA"."DBWHISPER_KNOWLEDGE"
ORDER BY VECTOR_DISTANCE("EMB", TO_VECTOR(?, 512, FLOAT32), COSINE) ASC
FETCH FIRST 4 ROWS ONLY;
```

### 2. SQL 分析工作台

1. 选择数据库方言（MySQL / OceanBase MySQL / OceanBase Oracle / Oracle / PostgreSQL / 达梦 DM8/DM9）。
2. 粘贴 SQL，并粘贴对应执行计划（支持 MySQL 表格文本、OceanBase 文本、Oracle 文本、PostgreSQL 文本、JSON 等格式）。
3. 点击解析/分析：左侧展示执行计划树与关键路径（每步直接标「正常 / 要留意 / 异常」并给 DBA 口径建议），右侧展示问题清单、规则诊断与分析报告。**点任意一步**都会在完整的原始 SQL 上，把这一步对应的片段标黄（例如 `SORT3` 对上 `ORDER BY ...`、`SLCT2` 对上 `WHERE ...`、`CSCN2` 对上 `FROM` 与 `WHERE`），并配一句大白话，让看不懂计划的人也能对上「这一步在干我写的哪句话」。页面顶部还会给整份计划一句体检结论（异常 / 要留意 / 正常，以及最该先看哪一步）。**工作台的方言、SQL、计划、分析结果、选中步骤与贴回的查询结果都自动存浏览器本地**，切换页面或刷新后回来还在；连接密码不保存，可用「清空工作台」重来。
4. **点异常 / 要留意的步骤**（**正常步骤只给结论说明和上面的片段指向，不展示查询 SQL**），说明下方先列出「先判断的异常点」和「已从原始 SQL 识别」到的表、条件列、排序列，再紧跟一块「说明补充：针对异常点的查询」。查询 SQL 是依据**原始 SQL** 与**该步命中的异常点**现造的：表名、条件列、WHERE 条件全部自动填好，没有 `<...>` 占位符，也不是通用体检清单。例如原 SQL 是 `SELECT * FROM orders WHERE status = 'PAID' ORDER BY created_at DESC` 且第 6 步 `CSCN2` 判为异常，会给出 `DBA_IND_COLUMNS ... COLUMN_NAME IN ('STATUS','CREATED_AT')`、`SELECT COUNT(*) FROM orders WHERE status = 'PAID';`、`DBA_TABLES`、`DBA_TAB_COLUMNS`、`SYSSTATS` 这类针对该疑点的取证语句，每条写明「针对哪个异常点」「结果怎么看」，可单条或一次复制全部。把 SQL 拿到达梦里跑，**结果原样贴回对应卡片**（按步骤存本地，切页面不丢），再点「复制给 AI（含原始 SQL 和计划）」，得到一条完整消息：任务口径 + 原始 SQL + 计划原文 + 异常点 + 每条 SQL 及实际查询结果 + 改完验证步骤，发给旁边的 AI 即可让它**结合原始 SQL 和执行计划回复调优方向**（优先不动 SQL 的 DBA 动作，不许编数据）；这条消息里也带上「这一步对应原始 SQL 的哪几段」，与界面标黄的是同一份说明。没跑的查询会标「未执行」。验证 SQL 已自动填入原始 SQL（达梦 `EXPLAIN FOR SELECT ...;`），补索引、收集统计信息这类动作由 AI 在调优方向里给，工具侧不下发通用动作模板。
5. 本项目调用大模型时也注入同源上下文，口径一致；正常步骤后端同样不生成排查 SQL。旧的全局清单与「新计划回填」面板已移除，排查 SQL 只跟着具体步骤走。本地还存着改版前的步骤上下文时，页面会自动重取一次，无需手动重新解析。
6. MySQL / OceanBase MySQL / PostgreSQL / 达梦 DM8/DM9 支持「自动获取」模式：填写连接信息由后端调用 `EXPLAIN` 获取执行计划（依赖已安装的 `pymysql`、`psycopg`、`dmPython`，达梦默认端口 5236，优先使用 `EXPLAIN FOR`；Oracle / OceanBase Oracle 请粘贴文本计划）。达梦文本计划形如 `#CSCN2: [12, 986420, 96]; INDEX33555476(ORDERS)`，支持 `Predicate Information` 段与列式 `EXPLAIN FOR` 结果。

### 3. 设置

可在页面测试大模型连接、Embedding（本地/API）、达梦向量库连接与搜索连接，测试结果在对应按钮旁内联显示；也可恢复默认设置。保存设置会重置内存中的向量库连接。

## 主要接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/health`、`/api/health` | 健康检查 |
| GET | `/api/dialects` | 支持的数据库方言 |
| GET / PUT | `/api/settings` | 读取 / 保存配置 |
| POST | `/api/settings/reset` | 重置配置 |
| POST | `/api/test-llm` | 测试大模型连接 |
| POST | `/api/test-search` | 测试搜索连接 |
| GET | `/api/embedding/info` | 本地 Embedding 模型状态与维度 |
| POST | `/api/test-embedding` | 测试当前 Embedding 方式 |
| POST | `/api/test-dameng` | 测试达梦向量库连接与版本 |
| POST | `/api/knowledge/upload` | 上传文档（≤100 MB） |
| GET | `/api/knowledge/stats` | 知识库统计 |
| GET | `/api/knowledge/documents` | 文档清单与版本（`?include_history=true` 含历史版本） |
| DELETE | `/api/knowledge/documents/{doc_id}` | 删除单个文档 |
| POST | `/api/knowledge/documents/{doc_id}/restore` | 回滚到某历史版本 |
| GET | `/api/knowledge/chunks` | 查看某文档的实际切片（`doc_id` / `limit` / `offset`） |
| GET | `/api/knowledge/health` | 整库切片质量体检与建议 |
| POST | `/api/knowledge/verify` | 检索验证（`{"query": "...", "top_k": 5}`） |
| POST | `/api/knowledge/chunk-preview` | 上传文件对比四种切片策略（不入库） |
| DELETE | `/api/knowledge` | 清空知识库 |
| POST | `/api/chat` | 知识库问答（支持附件、深度检索、联网搜索） |
| POST | `/api/sql/parse` | 解析执行计划 |
| POST | `/api/sql/analyze` | 执行计划分析（规则 / 大模型），返回排查 SQL 与 AI 上下文 |
| POST | `/api/sql/dba-context` | 依据原始 SQL 与执行计划异常点生成针对性取证 SQL，返回 `step_contexts`（每步查询/验证 SQL、`target`、`sql_facts`、`abnormal_points`、`sql_links`/`sql_link_text` 指向原始 SQL 的对应片段、专属上下文包，以及 `original_sql`/`plan_text`/`step_summary`/`task_prompt` 供前端拼接实际查询结果）；正常步骤不生成查询 SQL，纯本地规则，不调大模型 |

## 数据与备份

- `data/chroma/`：Chroma 向量库持久化数据。
- `data/uploads/`：上传文档副本（版本回滚的数据来源）。
- `data/documents.json`：文档台账与版本历史（建议纳入版本管理/备份）。
- `backend/settings.json`：包含 API Key 等配置，请勿提交到版本库（已在 `.gitignore` 中忽略）。
- 清空知识库会按台账逐个删除向量记录与上传副本、清空会话历史；达梦向量库模式下不删本地 `data/chroma`（该模式本来不用它）。删除单文档与清空走同一套安全删除逻辑。

## 常见问题

- **端口被占用**：先结束占用 8000 / 5173 的进程，或修改启动命令中的端口（前端代理见 `frontend/vite.config.ts`）。
- **知识库提示需要 Embedding API**：默认已切换为项目内置本地模型，无需任何 Key。只有手动切到「外部 API」时才需要配置支持 `/embeddings` 的服务。
- **达梦向量库连接失败**：确认 `D:\dmdbms\data\DAMENGRAG\dm.ini` 中 `PORT_NUM` 为 5236 且服务已启动；在设置页填写正确的 SYSDBA 密码；驱动 `dmPython` 需与 Python 版本一致（本项目 venv 为 3.14，使用 `dmPython.cp314-win_amd64.pyd` 及同目录 `dm*.dll`，已复制到 `.venv\Lib\site-packages`）。DM9 才支持 `VECTOR` 类型与 `VECTOR_DISTANCE`，DM8 请改用本地 Chroma / FAISS。
- **文档索引失败：Error code: 404 - Not Found**：当前大模型服务不提供 Embedding 接口（如 DeepSeek 仅有 `/chat/completions`）。请在「系统设置 → Embedding 与向量库」单独填写支持 Embedding 的 Base URL、独立 API Key 与模型名（如 `https://api.siliconflow.cn/v1` + `BAAI/bge-m3`、OpenAI 或本地 Ollama），大模型配置保持不变即可。另需确认 Base URL 是否包含 `/v1`、模型名是否受该服务支持。
- **上传含 © / emoji / 生僻字的文档报 `'gbk' codec can't encode character`**：Windows 下 dmPython 默认按系统 GBK 编码绑定参数，遇到非 GBK 字符会在写入 CLOB 时抛 `UnicodeEncodeError`。本项目已在所有达梦连接上显式指定 `local_code=1`（UTF-8，与达梦默认 `UNICODE_FLAG=1` 一致），中文与特殊字符均无损；若换机后仍出现，说明 dmPython 版本过旧不支持该参数，请升级驱动或临时改用本地 Chroma / FAISS。
- **达梦自动获取失败**：需安装 `dmPython` 并配置 DPI 动态库（Linux 下设置 `LD_LIBRARY_PATH` 指向 `$DM_HOME/bin`），默认端口 5236；也可直接粘贴 `EXPLAIN` 文本计划，离线可用。
- **启用重排报错**：重排依赖 `sentence-transformers`（未列入依赖），关闭「启用重排」即可。
- **启动脚本找不到 Node.js**：安装 Node.js 20+ 并确保 `node` 在 PATH 中。
- **前端依赖安装提示 esbuild postinstall**：不影响构建与开发（当前已验证 `npm run build` 正常）。
- **AI 诊断一直转圈 / 报告出不来**：推理类模型（如 `deepseek-v4-pro`）单次可能要 90～140 秒。分析链路已把超时压到 90 秒、只重试 1 次，超时自动回退本地规则报告，页面不会一直转，结论与排查 SQL 照常可用；想明显提速可在设置里把默认模型换成 `deepseek-chat`（约 7 秒），知识库问答的全局超时/重试不受影响。
- **页面只剩裸 HTML、样式全丢**：Vite 开发服务长时间运行、且 `styles.css` 被脚本直接改写后，可能返回空的 CSS 模块（`/src/styles.css` 里 `__vite__css=""`），而构建产物 `dist/assets/*.css` 正常。重启 Vite dev server 并在浏览器 Ctrl+F5 强制刷新即可；应急可直接访问 `http://127.0.0.1:8000/`（后端托管的 dist 页面）。
- **清空知识库提示 500**：已修复（安全删除会抛 `SystemExit`，需以 `BaseException` 兜底；达梦模式不动 `data/chroma`；按台账单文件删副本），空库与有文档两种情况现均返回 200。
- **切换页面或刷新后执行计划不见了**：现已用浏览器本地存储保留 SQL、计划、分析结果、选中步骤与贴回的查询结果（连接密码不存）；若仍不见，先 Ctrl+F5，并确认没点过「清空工作台」。
- **设置页点「测试」看不到成功提示**：测试结果已改到对应按钮旁内联显示，不用再到视口外找提示。
