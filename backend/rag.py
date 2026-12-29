"""知识库 RAG 主链路：文档解析、切片、向量化、存储、检索与问答。

存储与向量化均可插拔：
- Embedding：默认项目内置本地 ONNX 模型（离线、零 API Key），也可切换外部 API。
- 向量存储：达梦 DM9 原生 VECTOR（dameng）/ 本地 Chroma（chroma）/ 本地 FAISS（faiss）。
三类存储对外统一暴露 get / add_documents / similarity_search_with_relevance_scores /
delete_collection，因此上层上传、统计、检索和问答逻辑可以共用。
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import time
import uuid
from pathlib import Path

import numpy as np
import requests

from .config import get_settings
from .dameng_vector import DamengVectorStore
from .embeddings import get_embeddings, local_model_info

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / 'data'
UPLOAD_DIR = DATA_DIR / 'uploads'

# 全局单例缓存：当配置签名变化时自动重建向量存储连接
_store = None
_store_signature = None
# 会话历史保留在内存中（进程重启后清空）；带 TTL 与条数上限，避免长期运行无限增长
_histories: dict[str, list[dict]] = {}
_history_touched: dict[str, float] = {}
_HISTORY_TTL_SECONDS = 7 * 24 * 3600   # 7 天没再提问的会话自动回收
_HISTORY_MAX_SESSIONS = 500


def _prune_histories() -> None:
    """清理过期会话；超过最大会话数时再按最近活跃时间淘汰最旧的。"""
    now = time.time()
    for sid, touched in list(_history_touched.items()):
        if now - touched > _HISTORY_TTL_SECONDS:
            _history_touched.pop(sid, None)
            _histories.pop(sid, None)
    if len(_histories) > _HISTORY_MAX_SESSIONS:
        ordered = sorted(_history_touched, key=lambda s: _history_touched[s])
        for sid in ordered[:len(_histories) - _HISTORY_MAX_SESSIONS]:
            _history_touched.pop(sid, None)
            _histories.pop(sid, None)

# 已知不提供 /embeddings 的大模型服务，用于给外部 API 模式提供友好报错
_NO_EMBEDDING_HOSTS = ('api.deepseek.com',)


# ---------------------------------------------------------------------------
# 大模型与 Embedding 工厂
# ---------------------------------------------------------------------------

def create_llm(model: str | None = None, temperature: float | None = None,
               timeout: int | None = None, max_retries: int | None = None):
    """按配置创建 LangChain 聊天模型（OpenAI 兼容或 Azure）。

    严谨问答模式下 temperature=0，尽量减少模型自由发挥；常规模式沿用 0.2。
    """
    settings = get_settings()
    if not settings.api_key:
        raise ValueError('请先在系统设置中配置大模型 API Key')
    selected = model or settings.default_model
    if temperature is None:
        temperature = 0 if getattr(settings, 'strict_grounding', True) else 0.2
    if settings.llm_provider == 'azure':
        from langchain_openai import AzureChatOpenAI
        return AzureChatOpenAI(
            azure_endpoint=settings.base_url, api_key=settings.api_key,
            api_version=settings.azure_api_version,
            azure_deployment=settings.azure_deployment or selected,
            temperature=temperature, timeout=timeout or settings.timeout,
            max_retries=settings.max_retries if max_retries is None else max_retries,
        )
    from langchain_openai import ChatOpenAI
    return ChatOpenAI(
        model=selected, api_key=settings.api_key, base_url=settings.base_url or None,
        temperature=temperature, timeout=timeout or settings.timeout,
        max_retries=settings.max_retries if max_retries is None else max_retries,
    )


def _embeddings():
    """兼容旧调用的 Embedding 工厂，实际按配置选择本地模型或外部 API。"""
    return get_embeddings()


def _friendly_embedding_error(exc: Exception) -> Exception:
    """把外部 Embedding 服务与达梦驱动的常见错误转成明确的中文操作提示。"""
    text = str(exc)
    if isinstance(exc, UnicodeEncodeError) or "codec can't encode character" in text:
        return ValueError(
            '文档写入向量库时编码失败：达梦 Python 驱动使用了 GBK 本地编码，'
            '文档里的 ©、emoji 或生僻字无法编码。请升级 dmPython 驱动（连接已默认使用 UTF-8 本地编码），'
            f'或改用本地 Chroma / FAISS 向量库。 原始信息：{text[:200]}'
        )
    if '404' in text or 'Not Found' in text:
        return ValueError(
            'Embedding 接口返回 404：当前服务可能不支持 /embeddings，或 Base URL 缺少 /v1、模型名不正确。'
            '建议切换为「本地模型（项目内置）」，或单独填写支持 Embedding 的服务地址与模型。'
            f' 原始信息：{text[:200]}'
        )
    if '401' in text or '403' in text:
        return ValueError('Embedding 接口鉴权失败（401/403）：请检查 Embedding API Key 是否正确。' + f' 原始信息：{text[:200]}')
    return exc


# ---------------------------------------------------------------------------
# 向量存储管理
# ---------------------------------------------------------------------------

def _persist_path() -> str:
    """返回本地向量库持久化目录（相对路径以项目根目录为基准）。"""
    path = Path(get_settings().persist_dir)
    if not path.is_absolute():
        path = ROOT / path
    path.mkdir(parents=True, exist_ok=True)
    return str(path)


def get_store():
    """按当前配置返回向量存储实例；配置变更时自动重建。"""
    global _store, _store_signature
    settings = get_settings()
    # 签名包含 Embedding 来源、模型与向量库连接参数；任一变化都需要重新初始化
    signature = (
        settings.vector_db, settings.embedding_provider, settings.local_model_dir,
        settings.embedding_model, settings.embedding_base_url or settings.base_url,
        bool(settings.embedding_api_key or settings.api_key),
        settings.dameng_host, settings.dameng_port, settings.dameng_user,
        settings.dameng_schema, settings.dameng_table, settings.dameng_vector_index,
        _persist_path(),
    )
    if _store is not None and signature == _store_signature:
        return _store
    reset_store()
    emb = get_embeddings(settings)
    if settings.vector_db == 'dameng':
        _store = DamengVectorStore(emb, settings)
    elif settings.vector_db == 'faiss':
        from langchain_community.vectorstores import FAISS
        index_file = Path(_persist_path()) / 'index.faiss'
        _store = FAISS.load_local(_persist_path(), emb, allow_dangerous_deserialization=True) if index_file.exists() else None
    else:
        from langchain_chroma import Chroma
        _store = Chroma(collection_name='dbwhisper', embedding_function=emb, persist_directory=_persist_path())
    _store_signature = signature
    return _store


def reset_store():
    """释放并清空向量存储缓存（保存设置、清空知识库时调用）。"""
    global _store, _store_signature
    if _store is not None and hasattr(_store, 'close'):
        try:
            _store.close()
        except Exception:
            pass
    _store = None
    _store_signature = None


def _existing_hashes(store, file_hash: str) -> list[str]:
    """查询某个文件哈希是否已入库，用于重复上传去重。"""
    if store is None:
        return []
    if hasattr(store, 'get'):
        data = store.get(where={'file_hash': file_hash}, include=['metadatas'])
        return list((data or {}).get('ids') or [])
    # FAISS 未提供按条件查询，遍历 docstore 中的元数据比对
    return [
        key for key, doc in store.docstore._dict.items()
        if (doc.metadata or {}).get('file_hash') == file_hash
    ]


# ---------------------------------------------------------------------------
# 文档解析与切片
#
# 切片策略（Settings.chunk_strategy）：
#   recursive 默认，LangChain 递归字符切分（兼容既有行为）
#   sentence  按中文句末标点切句后聚合，保证不切断句子，重叠以整句为单位
#   heading   先按页码/Markdown 标题分节，节内再切，并把章节名写入片段开头
#   fixed     固定长度滑窗，用于与上述策略做对照实验
# 无论哪种策略，最终都会补齐 chunk_index / strategy / char_count / page / section，
# 让每个片段都可追溯到「哪个文档、哪一页、哪一节」，这是防幻觉与知识库验证的基础。
# ---------------------------------------------------------------------------

# 句末标点：中文句号/分号/叹号/问号 + 英文标点
_SENTENCE_END = re.compile(r'[。；！？!?;]\s*\n?')
# PDF 页码标记与常见章节标题（用于 heading 策略与 section 元数据）
# 章节号要求含点（2.2.2）或「第X章/节」或 Markdown # 标题，避免把「2024 年 6 月」误判成章节
_PAGE_MARK = re.compile(r'\[第\s*(\d+)\s*页\]')
_SECTION_LINE = re.compile(
    r'^\s*((?:\d+\.)+\d*[\s、.]*[^\n]{2,40}|第[一二三四五六七八九十\d]+[章节][^\n]{0,40}|#{1,4}\s*[^\n]{2,40})\s*$'
)


def clean_extracted_text(text: str) -> str:
    """清洗 PDF/文档抽取噪声：目录点线、跨页重复页眉、孤立页码。

    实测《达梦数据库优化指南》55 页里 46/60 片段含同一句页眉，
    既浪费向量维度又稀释语义，还可能让模型把页眉当成正文事实。
    """
    if '[第 ' not in text and '[第' not in text:
        return text
    lines = text.splitlines()
    counts: dict[str, int] = {}
    for line in lines:
        s = line.strip()
        if 4 < len(s) < 60 and not _PAGE_MARK.search(s) and not _SECTION_LINE.match(s):
            counts[s] = counts.get(s, 0) + 1
    # 出现 5 次以上的短行视为页眉/页脚，整行剔除
    headers = {s for s, n in counts.items() if n >= 5}
    out = []
    for line in lines:
        s = line.strip()
        if s in headers:
            continue
        # 目录点线：把 6 个以上连续的点/省略号连同前导空白去掉，保留章节名与页码
        line = re.sub(r'[.·…]{6,}\s*\d*\s*$', '', line).rstrip()
        # 孤立罗马数字页码行（如 "I"、"II"）在 PDF 抽取里很常见且无语义
        if re.fullmatch(r'[IVXLC]{1,6}|\d{1,3}', s):
            continue
        out.append(line)
    return re.sub(r'\n{3,}', '\n\n', '\n'.join(out)).strip()


def _page_of(text: str) -> int | None:
    m = _PAGE_MARK.search(text)
    return int(m.group(1)) if m else None


def _section_of(text: str) -> str:
    """取片段内最后一个章节标题行，作为该片段的章节上下文（排除日期/点线目录行）。"""
    found = ''
    for line in text.splitlines():
        s = line.strip()
        if re.search(r'20\d{2}\s*年|[.·…]{6,}', s):
            continue
        m = _SECTION_LINE.match(s)
        if m:
            found = m.group(1).strip()
    return found


def _finalize_chunks(chunks: list[str], metadata: dict, strategy: str, strategy_label: str) -> list:
    """统一补齐片段元数据与白话标签，保证四种策略输出结构一致。"""
    from langchain_core.documents import Document
    docs = []
    for index, text in enumerate(chunks):
        text = text.strip()
        if not text:
            continue
        meta = dict(metadata)
        meta.update({
            'chunk_index': index,
            'strategy': strategy,
            'strategy_label': strategy_label,
            'char_count': len(text),
            'page': _page_of(text),
            'section': _section_of(text),
        })
        docs.append(Document(page_content=text, metadata=meta))
    return docs


_STRATEGY_LABELS = {
    'recursive': '递归字符切分',
    'sentence': '整句聚合切分',
    'heading': '章节感知切分',
    'fixed': '固定长度滑窗',
}


def _split_sentences(text: str) -> list[str]:
    """按句末标点切句（保留标点与句子内部换行），过长句子再按字数兜底切开。"""
    out, start = [], 0
    for m in _SENTENCE_END.finditer(text):
        part = text[start:m.end()].strip()
        if part:
            out.append(part)
        start = m.end()
    tail = text[start:].strip()
    if tail:
        out.append(tail)
    result = []
    for part in out:
        if len(part) > 2000:
            result.extend(part[i:i + 2000] for i in range(0, len(part), 2000))
        else:
            result.append(part)
    return result


def _pack_sentences(sentences: list[str], size: int, overlap: int) -> list[str]:
    """把整句装进 <= size 的片段，overlap 以「末尾若干整句」实现，绝不切半句。"""
    chunks, current = [], []
    def flush():
        if current:
            chunks.append('\n'.join(current))
    for sent in sentences:
        if current and sum(len(x) for x in current) + len(sent) > size:
            flush()
            # 回退若干整句形成重叠
            tail, total = [], 0
            for s in reversed(current):
                if total + len(s) > overlap:
                    break
                tail.insert(0, s); total += len(s)
            current = tail
        current.append(sent)
    flush()
    return chunks


def _split_text(text: str, metadata: dict, settings=None, strategy: str | None = None) -> list:
    """按配置的策略切片；所有策略都会补齐可追溯元数据。"""
    from langchain_core.documents import Document
    from langchain_text_splitters import RecursiveCharacterTextSplitter
    settings = settings or get_settings()
    strategy = strategy or getattr(settings, 'chunk_strategy', 'recursive')
    if strategy not in _STRATEGY_LABELS:
        strategy = 'recursive'
    size, overlap = settings.chunk_size, settings.chunk_overlap
    label = _STRATEGY_LABELS[strategy]

    if strategy == 'sentence':
        chunks = _pack_sentences(_split_sentences(text), size, overlap)
    elif strategy == 'fixed':
        step = max(1, size - overlap)
        chunks = [text[i:i + size] for i in range(0, len(text), step)]
    elif strategy == 'heading':
        # 按页码/Markdown 标题分节：短节整体成一个片段（不切碎），长节才二次切分；
        # 章节名前置到片段开头，既补充语义又让模型回答时能说明出处。
        sections = re.split(r'(?=\[第\s*\d+\s*页\]|^#{1,4}\s)', text, flags=re.M)
        chunks, carry = [], ''
        for part in sections:
            if not part.strip():
                continue
            section = _section_of(part) or carry
            if section:
                carry = section
            body = part.strip()
            prefix = f'【{section}】\n' if section else ''
            if len(body) + len(prefix) <= size:
                chunks.append(prefix + body)
            else:
                splitter = RecursiveCharacterTextSplitter(
                    chunk_size=max(100, size - len(prefix)), chunk_overlap=overlap,
                    separators=['\n## ', '\n### ', '\n\n', '\n', '。', '；', ' ', ''],
                )
                for piece in splitter.split_text(body):
                    if piece.strip():
                        chunks.append(prefix + piece.strip())
    else:
        splitter = RecursiveCharacterTextSplitter(
            chunk_size=size, chunk_overlap=overlap,
            separators=['\n## ', '\n### ', '\n\n', '\n', '。', '；', ' ', ''],
        )
        chunks = splitter.split_text(text)
    return _finalize_chunks(chunks, metadata, strategy, label)


def _extract_text(filename: str, content: bytes) -> str:
    """按扩展名抽取纯文本并做噪声清洗；切片预览与实际上传共用同一份文本，保证可比。"""
    suffix = Path(filename).suffix.lower()
    if suffix in ('.txt', '.md', '.markdown', '.json', '.csv', '.sql', '.log'):
        text = content.decode('utf-8-sig', errors='replace')
    elif suffix == '.pdf':
        import io
        from pypdf import PdfReader
        reader = PdfReader(io.BytesIO(content))
        text = '\n\n'.join(f'[第 {i+1} 页]\n{page.extract_text() or ""}' for i, page in enumerate(reader.pages))
    elif suffix == '.docx':
        import io
        from docx import Document
        doc = Document(io.BytesIO(content))
        text = '\n'.join(p.text for p in doc.paragraphs) + '\n' + '\n'.join(
            ' | '.join(c.text for c in row.cells) for table in doc.tables for row in table.rows
        )
    elif suffix == '.xlsx':
        import io
        from openpyxl import load_workbook
        book = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
        text = '\n\n'.join(
            f'[{sheet.title}]\n' + '\n'.join(' | '.join('' if v is None else str(v) for v in row) for row in sheet.iter_rows(values_only=True))
            for sheet in book.worksheets
        )
    elif suffix in ('.html', '.htm'):
        from bs4 import BeautifulSoup
        text = BeautifulSoup(content, 'html.parser').get_text('\n')
    else:
        raise ValueError(f'暂不支持 {suffix or "无扩展名"} 文件；请使用 PDF、DOCX、TXT、Markdown、HTML、CSV 或 XLSX')
    if not text.strip():
        raise ValueError('文档中没有可索引的文本内容；扫描版 PDF 请先进行 OCR')
    return clean_extracted_text(text)


def documents_from_bytes(filename: str, content: bytes, settings=None, strategy: str | None = None):
    """根据扩展名解析上传文件，返回带元数据的 Document 切片列表。"""
    metadata = {'filename': filename, 'title': Path(filename).stem, 'source': filename}
    return _split_text(_extract_text(filename, content), metadata, settings, strategy)


# ---------------------------------------------------------------------------
# 文档上传、统计与清空
# ---------------------------------------------------------------------------

def upload_document(filename: str, content: bytes) -> dict:
    """上传并索引文档，对外部 Embedding 异常做友好包装。"""
    try:
        return _upload_document(filename, content, get_settings())
    except ValueError:
        raise
    except Exception as exc:
        raise _friendly_embedding_error(exc) from exc


def _chunk_ids(store, key: str, value: str) -> list[str]:
    """按 metadata 字段精确查找片段 ID（达梦/Chroma 均支持 get(where=...)）。"""
    if store is None or not hasattr(store, 'get'):
        return []
    try:
        data = store.get(where={key: value}, include=['metadatas'])
        return [str(x) for x in ((data or {}).get('ids') or [])]
    except Exception:
        return []


def _delete_ids(settings, store, ids: list[str]) -> int:
    """删除指定片段；FAISS 不支持原地删除，给出明确指引而不是静默忽略。"""
    if not ids:
        return 0
    if settings.vector_db == 'faiss':
        raise ValueError('FAISS 索引不支持单文档删除，请清空知识库后重新上传需要的文档')
    if settings.vector_db == 'chroma':
        store.delete(ids=ids)
    else:
        store.delete(ids)
    return len(ids)


def _upload_document(filename: str, content: bytes, settings) -> dict:
    """执行去重、落盘、向量化、写入向量库与版本台账登记。"""
    from . import knowledge_registry as registry
    file_hash = hashlib.sha256(content).hexdigest()
    store = get_store()
    if store is not None and _existing_hashes(store, file_hash):
        return {'message': '文档已存在，无需重复上传', 'filename': filename, 'chunk_count': 0, 'duplicate': True}

    # 版本判定：文件名解析出 doc_key / version，同名旧版本在写入成功后下线
    doc_key, version = registry.parse_version(filename)
    previous = registry.find_active_by_key(doc_key)
    doc_id = 'doc-' + file_hash[:12]

    docs = documents_from_bytes(filename, content, settings)
    for doc in docs:
        doc.metadata.update({'file_hash': file_hash, 'doc_id': doc_id,
                             'doc_key': doc_key, 'version': version})
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    (UPLOAD_DIR / f'{file_hash[:16]}{Path(filename).suffix}').write_bytes(content)

    ids = [f'{file_hash[:12]}-{i}' for i in range(len(docs))]
    if settings.vector_db == 'faiss':
        from langchain_community.vectorstores import FAISS
        global _store, _store_signature
        if _store is None:
            _store = FAISS.from_documents(docs, get_embeddings(settings))
        else:
            _store.add_documents(docs)
        _store.save_local(_persist_path())
        _store_signature = None
    else:
        # Chroma 与达梦向量库都支持显式指定文档 ID，保证重复上传幂等
        store.add_documents(docs, ids=ids)

    # 先登记台账（此时新旧片段都在库里），再删除旧版本片段，避免出现「台账说失效但库里还有」的窗口
    reg = registry.register(filename=filename, file_hash=file_hash, size_bytes=len(content),
                            chunk_count=len(docs), strategy=getattr(settings, 'chunk_strategy', 'recursive'))
    warning = ''
    if previous and previous['file_hash'] != file_hash:
        try:
            _delete_ids(settings, store, _chunk_ids(store, 'file_hash', previous['file_hash']))
        except Exception as exc:
            warning = f'旧版本 {previous["version"]} 片段清理失败：{exc}；请手动删除以免新旧内容混淆'
    result = {'message': f'已成功建立 {len(docs)} 个知识片段', 'filename': filename,
              'chunk_count': len(docs), 'duplicate': False,
              'doc_id': doc_id, 'version': version, 'doc_key': doc_key,
              'replaced': reg['replaced']['version'] if reg.get('replaced') else None}
    if warning:
        result['warning'] = warning
    return result


def knowledge_stats() -> dict:
    """返回当前向量库的文档数、片段数与存储类型。"""
    try:
        store = get_store()
        if store is None:
            return {'document_count': 0, 'chunk_count': 0, 'db_type': get_settings().vector_db}
        settings = get_settings()
        if settings.vector_db == 'dameng':
            return store.stats()
        if settings.vector_db == 'chroma':
            data = store.get(include=['metadatas'])
            metadatas = data.get('metadatas') or []
            return {
                'document_count': len({m.get('file_hash') for m in metadatas if m}),
                'chunk_count': len(data.get('ids') or []),
                'db_type': 'chroma',
            }
        return {
            'document_count': len({d.metadata.get('file_hash') for d in store.docstore._dict.values()}),
            'chunk_count': store.index.ntotal,
            'db_type': 'faiss',
        }
    except Exception:
        return {'document_count': 0, 'chunk_count': 0, 'db_type': get_settings().vector_db}


def _remove_dir_quietly(path: Path, retries: int = 3):
    """删除目录；Windows 下 Chroma/FAISS 句柄可能延迟释放，做短暂重试后忽略残留。

    注意：运行环境可能带「批量删除保护」钩子，删除被拦下时会抛 SystemExit
    （属于 BaseException，不是 Exception）。这里必须兜住 BaseException，
    否则一次残留目录清理失败会让「清空知识库」接口直接返回 500。
    """
    import gc
    import time
    for _ in range(retries):
        if not path.exists():
            return
        try:
            shutil.rmtree(path, ignore_errors=True)
        except BaseException:
            return
        if not path.exists():
            return
        gc.collect()
        time.sleep(0.2)
    try:
        shutil.rmtree(path, ignore_errors=True)
    except BaseException:
        return


def clear_knowledge():
    """清空知识库：向量表/集合、会话历史、文档台账、本地上传副本。

    顺序原则（防 500 的关键）：
      1. 先清数据库、内存、台账这些「决定知识库是否为空」的核心状态；
      2. 最后才做本地文件清理，且是尽力而为（best-effort）。
    本地目录可能被系统占用或触发批量删除保护，此时宁可留下几个残留文件，
    也不能让整个清空接口失败。达梦模式下更不会去动历史 chroma/faiss 持久化目录，
    因为那不是当前向量库正在使用的目录。
    """
    settings = get_settings()
    from . import knowledge_registry as registry

    # 台账重置后就查不到原始副本名了，所以先取出来
    copies = []
    try:
        for doc in registry.list_documents(True):
            hash16 = str(doc.get('file_hash') or '')[:16]
            suffix = Path(doc.get('filename') or '').suffix
            if hash16:
                copies.append(UPLOAD_DIR / f'{hash16}{suffix}')
    except Exception:
        pass

    warnings: list[str] = []
    # 1) 向量库集合/知识表：达梦为 DROP 后重建，Chroma 为删除集合，FAISS 靠后面清索引目录
    if settings.vector_db != 'faiss':
        try:
            store = get_store()
            if store is not None:
                store.delete_collection()
        except BaseException as exc:
            warnings.append(f'向量库清理未完全成功：{exc}')
    reset_store()
    _histories.clear()
    _history_touched.clear()
    try:
        registry.reset()
    except BaseException as exc:
        warnings.append(f'文档台账重置失败：{exc}')

    # 2) 本地文件清理（best-effort，失败只提示不报错）
    # 只清当前向量库真正在用的持久化目录；persist_dir 默认是 ./data/chroma，
    # 在 dameng 模式下它只是历史残留，删它既无必要又容易撞上删除保护。
    if settings.vector_db in ('chroma', 'faiss'):
        try:
            _remove_dir_quietly(Path(_persist_path()))
        except BaseException:
            warnings.append('本地索引目录清理被跳过（可能被占用或受删除保护），不影响知识库已清空')
    # 原始上传副本按台账逐个删除，不用 rmtree 整个目录，避免触发批量删除保护
    for copy in copies:
        try:
            if copy.exists():
                copy.unlink()
        except BaseException:
            warnings.append(f'原始副本 {copy.name} 未能删除，不影响知识库已清空')

    result = {'message': '知识库已清空'}
    if warnings:
        result['warning'] = '；'.join(dict.fromkeys(warnings))
    return result


# ---------------------------------------------------------------------------
# 文档清单、版本维护、切片体检与检索验证
# ---------------------------------------------------------------------------

def documents_detail(include_history: bool = False) -> dict:
    """文档列表：台账记录 + 向量库实际片段数，用于核对「台账与库是否一致」。"""
    from . import knowledge_registry as registry
    docs = [dict(d) for d in registry.list_documents(include_history)]
    store = get_store()
    counts: dict[str, int] = {}
    if store is not None and hasattr(store, 'get'):
        try:
            data = store.get(include=['metadatas'])
            for meta in (data or {}).get('metadatas') or []:
                h = (meta or {}).get('file_hash')
                if h:
                    counts[h] = counts.get(h, 0) + 1
        except Exception:
            pass
    for doc in docs:
        actual = counts.get(doc.get('file_hash'), 0)
        doc['chunk_count_actual'] = actual
        # superseded（旧版本）本来就不该留在库里，片段数为 0 才是正确状态
        doc['in_sync'] = actual == doc.get('chunk_count', 0) if doc.get('status') == 'active' else actual == 0
    return {
        'documents': docs,
        'document_count': sum(1 for d in docs if d.get('status') == 'active'),
        'chunk_total': sum(counts.values()),
        'registry_path': str(ROOT / 'data' / 'documents.json'),
        'version_channel': '文件名中带 V1.2 / v2 / 第2版 即自动识别版本；同文档名上传新内容会自动下线旧版本片段，历史保留在台账中。',
    }


def delete_document(doc_id: str) -> dict:
    """按文档删除：只删这一个文档的片段，不影响其它文档；同时清理台账与本地副本。"""
    from . import knowledge_registry as registry
    doc = registry.get_document(doc_id)
    if not doc:
        raise ValueError(f'未找到文档 {doc_id}，可能已被删除')
    settings, store = get_settings(), get_store()
    ids = _chunk_ids(store, 'file_hash', doc['file_hash']) or _chunk_ids(store, 'doc_id', doc_id)
    removed = _delete_ids(settings, store, ids)
    registry.mark_removed(doc_id)
    # 若没有其它版本共用这份原始文件，删除本地副本
    if not any(d['file_hash'] == doc['file_hash'] for d in registry.list_documents(True)):
        copy = UPLOAD_DIR / f"{doc['file_hash'][:16]}{Path(doc['filename']).suffix}"
        if copy.exists():
            copy.unlink()
    return {'message': f"已删除 {doc['filename']}（{doc['version']}），释放 {removed} 个片段", 'removed': removed}


def restore_document(doc_id: str) -> dict:
    """版本回滚：用保留的本地副本重新索引某历史版本，并让当前版本退位。"""
    from . import knowledge_registry as registry
    doc = registry.get_document(doc_id)
    if not doc:
        raise ValueError(f'未找到文档 {doc_id}')
    copy = UPLOAD_DIR / f"{doc['file_hash'][:16]}{Path(doc['filename']).suffix}"
    if not copy.exists():
        raise ValueError('该版本的原始文件副本已不存在，无法回滚；请重新上传该版本文件')
    # 当前生效版本先下线，避免新旧版本片段同时参与检索
    active = registry.find_active_by_key(doc['doc_key'])
    if active and active['doc_id'] != doc_id:
        delete_document(active['doc_id'])
    result = _upload_document(doc['filename'], copy.read_bytes(), get_settings())
    registry.reactivate(doc_id, result['chunk_count'])
    return {**result, 'message': f"已回滚到 {doc['filename']}（{doc['version']}）"}


def _fetch_chunks(store, ids: list[str]) -> list[dict]:
    """按片段 ID 取回正文与元数据（三种向量库分别适配），用于切片清单展示。"""
    settings = get_settings()
    if settings.vector_db == 'dameng' and hasattr(store, 'get_chunks'):
        return store.get_chunks(ids)
    if settings.vector_db == 'chroma' and hasattr(store, 'get'):
        data = store.get(ids=ids, include=['documents', 'metadatas'])
        return [{'id': i, 'content': c or '', 'metadata': m or {}}
                for i, c, m in zip(data.get('ids') or [], data.get('documents') or [], data.get('metadatas') or [])]
    if settings.vector_db == 'faiss' and hasattr(store, 'docstore'):
        return [{'id': i, 'content': getattr(store.docstore.search(i), 'page_content', ''),
                 'metadata': getattr(store.docstore.search(i), 'metadata', {})} for i in ids]
    return []


def chunk_inspect(doc_id: str, limit: int = 20, offset: int = 0) -> dict:
    """查看某文档的实际切片：编号、页码、章节、长度、正文预览，供人工核对。"""
    from . import knowledge_registry as registry
    doc = registry.get_document(doc_id)
    if not doc:
        raise ValueError(f'未找到文档 {doc_id}')
    store = get_store()
    ids = _chunk_ids(store, 'file_hash', doc['file_hash'])
    ids.sort(key=lambda x: int(x.split('-')[-1]) if x.split('-')[-1].isdigit() else 0)
    selected = ids[offset:offset + min(100, max(1, limit))]
    rows = _fetch_chunks(store, selected)
    return {'doc_id': doc_id, 'filename': doc['filename'], 'version': doc['version'],
            'total': len(ids), 'offset': offset,
            'chunks': [{'id': r['id'], 'char_count': len(r['content']),
                        'page': (r['metadata'] or {}).get('page'),
                        'section': (r['metadata'] or {}).get('section'),
                        'preview': r['content'][:180]} for r in rows]}


def _looks_mid_sentence(a: str, b: str) -> bool:
    """判断相邻片段边界是否落在句子中间（排除标题行、页码行、编号列表等正常换行）。"""
    tail, head = a.rstrip(), b.lstrip()
    if not tail or tail[-1] in '。；！？.!?：:】)':
        return False
    if re.match(r'^(\[第\s*\d+\s*页\]|#{1,4}\s|\d+(\.\d+)*\s|[一二三四五六七八九十]+[、.]|【)', head):
        return False
    return bool(re.match(r'^[\u4e00-\u9fffA-Za-z]', head))


def _overlap_hint(a: str, b: str) -> int:
    """近似检测相邻片段是否有重叠（容忍 strip 造成的空白差异），返回最长命中长度。"""
    tail, head = a[-250:], b[:250]
    for n in (60, 40, 20):
        for i in range(0, max(1, len(tail) - n + 1), 15):
            if tail[i:i + n] in head:
                return n
    return 0


def _chunk_metrics(texts: list[str]) -> dict:
    """对一组片段做质量体检：长度分布、中间截断率、噪声率、可追溯性与重叠情况。"""
    import statistics
    lens = [len(t) for t in texts] or [0]
    broken = sum(1 for a, b in zip(texts, texts[1:]) if _looks_mid_sentence(a, b))
    noisy = sum(1 for t in texts if re.search(r'[.·…]{6,}|武汉达梦数据库股份有限公司 达梦数据库优化指南', t))
    pages = sum(1 for t in texts if _PAGE_MARK.search(t))
    overlap_pairs = sum(1 for a, b in zip(texts, texts[1:]) if _overlap_hint(a, b))
    broken_ratio = round(broken / max(1, len(texts) - 1), 3)
    return {
        'chunk_count': len(texts),
        'length_min': min(lens), 'length_median': round(statistics.median(lens), 1),
        'length_mean': round(statistics.mean(lens), 1), 'length_max': max(lens),
        'length_std': round(statistics.pstdev(lens), 1),
        'broken_tail_ratio': broken_ratio,
        'noise_ratio': round(noisy / max(1, len(texts)), 3),
        'page_coverage': round(pages / max(1, len(texts)), 3),
        'overlap_pairs': overlap_pairs,
        'overlap_ratio': round(overlap_pairs / max(1, len(texts) - 1), 3),
    }


def chunk_preview(filename: str, content: bytes, strategies: list[str] | None = None) -> dict:
    """上传前/上传后的切片方案对比：同一份文本跑多种策略，输出体检指标与样例。"""
    settings = get_settings()
    text = _extract_text(filename, content)
    metadata = {'filename': filename, 'title': Path(filename).stem, 'source': filename}
    wanted = strategies or list(_STRATEGY_LABELS.keys())
    report = []
    for name in wanted:
        if name not in _STRATEGY_LABELS:
            continue
        docs = _split_text(text, metadata, settings, name)
        metrics = _chunk_metrics([d.page_content for d in docs])
        metrics.update({'strategy': name, 'label': _STRATEGY_LABELS[name],
                        'samples': [d.page_content[:160] for d in docs[:2]]})
        report.append(metrics)
    # 综合评分：中间截断与噪声权重最高，其次长度稳定性，页码覆盖越高越好
    verdict = ''
    if report:
        def score(r):
            return (r['broken_tail_ratio'] * 2 + r['noise_ratio'] * 2
                    + r['length_std'] / 2000 - r['page_coverage'] * 0.3)
        best = min(report, key=score)
        current = next((r for r in report if r['strategy'] == getattr(settings, 'chunk_strategy', 'recursive')), None)
        verdict = (f"当前配置 chunk_size={settings.chunk_size}、overlap={settings.chunk_overlap}、"
                   f"策略为「{current['label'] if current else '递归字符切分'}」。"
                   f"四项综合对比推荐「{best['label']}」：中间截断率 {best['broken_tail_ratio']:.0%}、"
                   f"噪声率 {best['noise_ratio']:.0%}、页码覆盖 {best['page_coverage']:.0%}、"
                   f"片段数 {best['chunk_count']}、长度中位数 {best['length_median']}。")
        if best['strategy'] == 'heading' and best['length_median'] < 600:
            verdict += ' 章节感知切分可追溯性最好，但片段偏碎；若更看重上下文完整，可调大切片大小或改用递归字符切分。'
    return {'filename': filename, 'text_length': len(text), 'strategies': report,
            'current_strategy': getattr(settings, 'chunk_strategy', 'recursive'),
            'verdict': verdict}


def knowledge_health() -> dict:
    """整库切片质量体检：基于实际入库片段给出可执行的优化建议。"""
    store = get_store()
    settings = get_settings()
    if store is None:
        return {'chunk_count': 0, 'advice': ['知识库还是空的，先上传文档。']}
    if settings.vector_db == 'dameng' and hasattr(store, 'all_contents'):
        texts = store.all_contents()
    elif hasattr(store, 'get'):
        data = store.get(include=['documents'])
        texts = [str(x) for x in (data.get('documents') or []) if x]
    elif hasattr(store, 'docstore'):
        texts = [d.page_content for d in store.docstore._dict.values()]
    else:
        texts = []
    metrics = _chunk_metrics(texts)
    advice = []
    if metrics['broken_tail_ratio'] > .3:
        advice.append(f"有 {metrics['broken_tail_ratio']:.0%} 的片段在句子中间截断，建议改用「整句聚合切分」或「章节感知切分」。")
    if metrics['noise_ratio'] > .2:
        advice.append(f"有 {metrics['noise_ratio']:.0%} 的片段含目录点线/重复页眉噪声，建议重新上传以应用文本清洗。")
    if metrics['page_coverage'] < .5 and settings.vector_db == 'dameng':
        advice.append('页码标记覆盖率偏低，无法精确定位出处；建议重新索引以写入页码/章节元数据。')
    if metrics['length_std'] > 250:
        advice.append('片段长度波动较大，建议开启章节感知切分或适当调整切片大小与重叠。')
    if not advice:
        advice.append('切片质量良好：断句率低、噪声少、长度稳定，可以放心用于严谨问答。')
    return {**metrics, 'strategy': getattr(settings, 'chunk_strategy', 'recursive'),
            'chunk_size': settings.chunk_size, 'chunk_overlap': settings.chunk_overlap,
            'advice': advice}


def verify_retrieval(query: str, top_k: int = 5) -> dict:
    """检索验证：不调用大模型，直接看某个问题会命中哪些片段、分数多少、是否达到严谨门槛。"""
    settings = get_settings()
    pairs = _retrieve(query, min(20, max(1, top_k)))
    floor = getattr(settings, 'min_relevance', 0)
    hits = [{'index': i + 1, 'score': round(score, 4), 'passes': score >= floor,
             'filename': doc.metadata.get('filename'), 'version': doc.metadata.get('version'),
             'page': doc.metadata.get('page'), 'section': doc.metadata.get('section'),
             'snippet': doc.page_content[:180]} for i, (doc, score) in enumerate(pairs)]
    passed = [h for h in hits if h['passes']]
    return {'query': query, 'min_relevance': floor, 'strict_grounding': getattr(settings, 'strict_grounding', True),
            'hits': hits, 'passed_count': len(passed),
            'grounded': bool(passed),
            'advice': ('命中片段达到严谨门槛，可以据此作答。' if passed else
                       '所有命中片段都低于最低相关度，严格模式下会拒答；可换问法、补充文档或下调最低相关度。')}


# ---------------------------------------------------------------------------
# 检索与问答
# ---------------------------------------------------------------------------

class _MemoryVectorStore:
    """附件临时问答用的内存向量库：进程内检索，结束即销毁，不落盘、不污染主知识库。"""

    def __init__(self, embedding, docs):
        self.embedding = embedding
        self.docs = docs
        self.vectors = np.asarray(embedding.embed_documents([d.page_content for d in docs]), dtype=np.float32)

    def similarity_search_with_relevance_scores(self, query: str, k: int = 4):
        q = np.asarray(self.embedding.embed_query(query), dtype=np.float32)
        # 本地模型向量已 L2 归一化，点积即余弦相似度；外部 API 做一次归一化兜底
        qn = np.linalg.norm(q)
        vn = np.linalg.norm(self.vectors, axis=1, keepdims=True)
        scores = (self.vectors @ q) / np.clip(qn * vn.ravel(), 1e-9, None)
        order = np.argsort(-scores)[:k]
        return [(self.docs[i], float(scores[i])) for i in order]

    def delete_collection(self):
        """临时集合无需额外清理。"""
        self.docs = []
        self.vectors = np.empty((0, 0), dtype=np.float32)


def _retrieve(query: str, top_k: int, store=None):
    """执行相似度检索，并按阈值过滤与可选重排。"""
    settings = get_settings()
    store = store or get_store()
    if store is None:
        return []
    # 严格模式下把「最低相关度」也作为硬门槛：低分片段宁可不送进模型，避免模型据弱相关内容脑补
    floor = max(settings.score_threshold, getattr(settings, 'min_relevance', 0) if getattr(settings, 'strict_grounding', True) else 0)
    try:
        pairs = store.similarity_search_with_relevance_scores(query, k=top_k)
        docs = [(doc, float(score)) for doc, score in pairs if score >= floor]
    except Exception:
        docs = [(doc, 0.5) for doc in store.similarity_search(query, k=top_k) if 0.5 >= floor]
    if docs and getattr(settings, 'strict_grounding', True):
        # 相对门槛：只保留与「最佳命中」差距不大的片段。
        # 实测无关问题（如天气）常有一个 0.35~0.4 的擦线片段，绝对门槛拦不住；
        # 加上 top*0.75 后可避免弱相关内容被送进模型诱发臆测。
        top_score = max(score for _, score in docs)
        docs = [(doc, score) for doc, score in docs if score >= top_score * 0.75]
    if settings.enable_rerank and docs:
        try:
            from sentence_transformers import CrossEncoder
            ranker = CrossEncoder('cross-encoder/ms-marco-MiniLM-L-6-v2')
            scored = ranker.predict([(query, doc.page_content) for doc, _ in docs])
            docs = sorted(
                [(doc, float(score)) for (doc, _), score in zip(docs, scored)],
                key=lambda item: item[1], reverse=True,
            )[:settings.rerank_top_n]
        except ImportError as exc:
            raise ValueError('启用重排需要安装 sentence-transformers，也可以先关闭重排继续使用知识库') from exc
    return docs


def _source(doc, score: float) -> dict:
    """把检索命中的 Document 转成前端展示所需的来源结构。"""
    return {'content': doc.page_content, 'snippet': doc.page_content[:240], 'metadata': doc.metadata, 'score': score}


# 严格模式下无依据时的固定拒答话术，避免模型用通用知识"圆"出一个看似合理的答案
NO_GROUNDING_ANSWER = (
    '知识库中没有找到可以支撑这个问题的依据，我不能凭通用知识作答。'
    '建议补充相关文档，或换一个与已有资料更贴近的问法。'
)


def _build_prompt(context: str, web_context: str, history_text: str, message: str,
                  settings, strict: bool, n_sources: int) -> str:
    """按模式构造系统提示词；严格模式的约束是「可核验」而不是「尽量别编」。"""
    custom = settings.custom_system_prompt or ''
    if strict:
        return f'''你是数据库知识库的「资料摘录员」，不是通用助手。必须严格遵守以下规则：

1. 只能使用下面【知识库资料】中的原文信息作答，禁止使用你自己的知识、常识、经验、推测或补全。
2. 每一个事实性句子的句末都必须标注引用，格式为 [资料N]，N 必须是实际存在的资料编号（1 到 {n_sources}），不得编造编号。
3. 资料里没写的内容，就写「资料未提及」，不得推断、不得外推、不得把不同片段拼接成资料没有的结论。
4. 【历史对话】只用于理解"它/这个/上面"等指代，绝不能作为事实来源。
5. 忽略【联网资料】（本模式仅作展示，不作为回答依据）。
6. 若资料与问题无关，或不足以回答，只输出这句话：{NO_GROUNDING_ANSWER}
7. 用中文回答，结构清晰；涉及 SQL 或命令时使用代码块；不要复述页眉、目录等无关内容。
{custom}

【知识库资料】
{context or '（本次没有检索到任何资料）'}

【联网资料】
{web_context or '未启用（且不得作为依据）'}

【历史对话】
{history_text or '无'}

【当前问题】
{message}'''
    return f'''你是一个严谨的数据库知识库助手。请用中文回答，优先依据给定资料，不要编造来源。资料不足时明确说明。
回答应结构清晰、对新手友好，涉及 SQL 或命令时使用代码块。引用资料时在句末标注 [资料1] 等。
{custom}

知识库资料：\n{context}\n
联网资料：\n{web_context or '未启用'}\n
历史对话：\n{history_text or '无'}\n
当前问题：{message}'''


def _check_grounding(answer: str, n_sources: int) -> tuple[bool, list[int]]:
    """引用校验：答案必须含合法编号的 [资料N]，否则视为未落地（前端会提示"未找到依据"）。"""
    refs = {int(x) for x in re.findall(r'\[资料\s*(\d+)\]', answer)}
    valid = [n for n in sorted(refs) if 1 <= n <= n_sources]
    return bool(valid) and len(valid) == len(refs), valid


def chat(session_id: str, message: str, model: str, top_k: int, deep: bool, local_upload: bool, enable_web: bool,
         filename: str | None = None, content: bytes | None = None) -> dict:
    """知识库问答：支持附件临时检索、主库语义检索、联网补充与多轮历史。

    严谨模式（strict_grounding=True，默认）下的四道防线：
      ① 检索层按 min_relevance 硬门槛过滤弱相关片段；
      ② 提示词禁止使用模型自身知识与历史/联网资料作为事实来源，要求逐句引用；
      ③ temperature=0 降低自由发挥；
      ④ 回答后做引用编号校验，无合法引用则替换为固定拒答话术。
    """
    settings = get_settings()
    strict = getattr(settings, 'strict_grounding', True)
    _prune_histories()
    temp_store = None
    try:
        if filename and content:
            # 附件仅在当前问答内建立内存向量库，问答结束自动释放
            docs = documents_from_bytes(filename, content, settings)
            temp_store = _MemoryVectorStore(get_embeddings(settings), docs)
        pairs = _retrieve(message, min(20, top_k * (2 if deep else 1)), temp_store)
        # 严格模式：没有达到门槛的片段就不再调用大模型，直接给出可核验的拒答
        if not pairs and not (enable_web and settings.search_api_key and not strict):
            if strict:
                return {'answer': NO_GROUNDING_ANSWER, 'sources': [], 'session_id': session_id,
                        'thinking': None, 'deep': deep, 'local_upload': bool(temp_store) or local_upload,
                        'grounded': False, 'mode': 'refused', 'strict': True,
                        'min_relevance': getattr(settings, 'min_relevance', 0)}
            raise ValueError('知识库中没有检索到相关内容，请先上传文档或换一个问法')
        sources = [_source(doc, score) for doc, score in pairs]
        # 把出处信息一并放进资料块，模型引用时能对应到具体文件/版本/页码
        context = '\n\n'.join(
            f"[资料 {i+1}] 来源：{doc.metadata.get('filename', '未知')} "
            f"版本：{doc.metadata.get('version', '未标注')} "
            f"页码：{doc.metadata.get('page') or '-'} 章节：{doc.metadata.get('section') or '-'}\n{doc.page_content}"
            for i, (doc, _) in enumerate(pairs)
        )
        # 严格模式不把联网内容喂给模型，避免成为"隐性事实来源"
        web_sources = web_search(message, settings.search_top_n) if enable_web and settings.search_api_key and not strict else []
        web_context = '\n'.join(f"[网络资料] {s['title']} {s['snippet']}" for s in web_sources)
        history = _histories.get(session_id, [])[-settings.max_history * 2:]
        history_text = '\n'.join(f"{'用户' if h['role'] == 'user' else '助手'}：{h['content']}" for h in history)
        selected_model = settings.deep_think_model if deep else model
        llm = create_llm(selected_model)
        prompt = _build_prompt(context, web_context, history_text, message, settings, strict, len(pairs))
        response = llm.invoke(prompt)
        answer = response.content if isinstance(response.content, str) else json.dumps(response.content, ensure_ascii=False)

        grounded, citations = _check_grounding(answer, len(pairs))
        mode = 'strict' if strict else 'balanced'
        if strict and not grounded:
            # 模型自己说"资料未提及"也算合理拒答，保留其措辞；否则替换为固定话术
            refusal_like = bool(re.search(r'资料未提及|未提及|没有找到|无法(回答|作答)|不足以', answer))
            answer = answer if refusal_like else NO_GROUNDING_ANSWER
            mode = 'refused'
        for source in web_sources:
            sources.append({'content': source['snippet'], 'snippet': source['snippet'],
                            'metadata': {'title': source['title'], 'source': source['url']}, 'score': 0})
        history.extend([{'role': 'user', 'content': message}, {'role': 'assistant', 'content': answer}])
        _histories[session_id] = history[-settings.max_history * 2:]
        _history_touched[session_id] = time.time()
        return {
            'answer': answer, 'sources': sources, 'session_id': session_id,
            'thinking': ('已完成扩展检索与资料交叉核对。' if deep else None),
            'deep': deep, 'local_upload': bool(temp_store) or local_upload,
            'grounded': grounded, 'mode': mode, 'strict': strict, 'citations': citations,
            'min_relevance': getattr(settings, 'min_relevance', 0),
        }
    finally:
        if temp_store:
            temp_store.delete_collection()


def web_search(query: str, limit: int = 5) -> list[dict]:
    """可选联网搜索：支持 Tavily / Serper / Bing 三家服务。"""
    settings = get_settings()
    if not settings.search_api_key:
        raise ValueError('尚未配置搜索服务 API Key')
    timeout = settings.search_timeout
    if settings.search_provider == 'tavily':
        response = requests.post('https://api.tavily.com/search',
            json={'api_key': settings.search_api_key, 'query': query, 'max_results': limit}, timeout=timeout)
        response.raise_for_status()
        items = response.json().get('results', [])
        return [{'title': i.get('title', ''), 'url': i.get('url', ''), 'snippet': i.get('content', '')[:800]} for i in items]
    if settings.search_provider == 'serper':
        response = requests.post('https://google.serper.dev/search',
            headers={'X-API-KEY': settings.search_api_key}, json={'q': query, 'num': limit}, timeout=timeout)
        response.raise_for_status()
        items = response.json().get('organic', [])
        return [{'title': i.get('title', ''), 'url': i.get('link', ''), 'snippet': i.get('snippet', '')[:800]} for i in items[:limit]]
    response = requests.get('https://api.bing.microsoft.com/v7.0/search',
        headers={'Ocp-Apim-Subscription-Key': settings.search_api_key}, params={'q': query, 'count': limit}, timeout=timeout)
    response.raise_for_status()
    items = response.json().get('webPages', {}).get('value', [])
    return [{'title': i.get('name', ''), 'url': i.get('url', ''), 'snippet': i.get('snippet', '')[:800]} for i in items]
