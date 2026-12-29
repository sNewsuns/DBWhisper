"""知识库文档台账与版本维护。

为什么需要单独一个台账：
- 向量库（达梦 VECTOR / Chroma / FAISS）只存片段和 metadata，不记录「哪天上传了哪个版本、
  同一个文档的旧版本去哪了」。没有台账就无法回答"知识库里现在有哪些文档、是哪个版本"。
- 达梦官方手册常带版本号（如「达梦数据库优化指南（三）SQL优化V1.2.pdf」），
  新版本入库时必须让旧版本片段退出检索，否则新旧版本内容混在一起会导致回答自相矛盾。

版本维护渠道（本模块提供的能力）：
1. 文件名解析版本号：V1.2 / v2 / Rev3 / 第2版 等，自动识别为 version_label 与 doc_key。
2. 同 doc_key 上传新内容时：旧版本片段从向量库删除，台账里标记 superseded 并保留历史记录。
3. /api/knowledge/documents 列表 + include_history 查看版本沿革；单文档删除；有本地副本时可回滚。
4. 台账文件为 data/documents.json（纯文本 JSON，便于纳入 git / 备份 / 人工核对）。
"""

from __future__ import annotations

import json
import re
import threading
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REGISTRY_PATH = ROOT / 'data' / 'documents.json'

# 台账写入用进程内锁，避免并发上传时互相覆盖
_LOCK = threading.Lock()

# 常见版本号写法：V1.2、v2、Ver3.1、Rev2、第2版、(2024版)
_VERSION_PATTERNS = [
    re.compile(r'(?i)[_\s\-.(【\[]*(?:ver(?:sion)?|v|rev)\.?\s*(\d+(?:\.\d+){0,3})[)】\]\s._-]*'),
    re.compile(r'第\s*(\d+(?:\.\d+)*)\s*版'),
    re.compile(r'[（(]\s*(\d{4})\s*版\s*[)）]'),
]


def parse_version(filename: str) -> tuple[str, str]:
    """返回 (doc_key, version_label)：doc_key 去掉版本号后用于认定同一文档的不同版本。

    filename 不含扩展名。识别不到版本号时返回 ('原名', '未标注')。
    """
    stem = Path(filename).stem.strip()
    cleaned = stem
    label = ''
    for pattern in _VERSION_PATTERNS[:1]:
        m = pattern.search(stem)
        if m:
            label = 'V' + m.group(1)
            cleaned = (stem[:m.start()] + ' ' + stem[m.end():]).strip()
            break
    if not label:
        for pattern in _VERSION_PATTERNS[1:]:
            m = pattern.search(stem)
            if m:
                label = 'V' + m.group(1)
                cleaned = (stem[:m.start()] + ' ' + stem[m.end():]).strip()
                break
    # 折叠多余空白与尾部连字符，保证「SQL优化V1.2」与「SQL优化 V1.3」归一到同一 doc_key
    cleaned = re.sub(r'\s+', '', cleaned).strip(' -_')
    return (cleaned or stem, label or '未标注')


def _load() -> dict:
    """读取台账；文件不存在或损坏时返回空台账（不阻塞知识库使用）。"""
    if not REGISTRY_PATH.exists():
        return {'documents': [], 'next_id': 1}
    try:
        data = json.loads(REGISTRY_PATH.read_text(encoding='utf-8'))
        if isinstance(data.get('documents'), list):
            return data
    except (json.JSONDecodeError, OSError):
        pass
    return {'documents': [], 'next_id': 1}


def _save(data: dict) -> None:
    REGISTRY_PATH.parent.mkdir(parents=True, exist_ok=True)
    REGISTRY_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')


def list_documents(include_history: bool = False) -> list[dict]:
    """返回文档台账；默认只给 active（当前生效）文档，include_history=True 附带历史版本。"""
    data = _load()
    docs = data.get('documents', [])
    if include_history:
        return sorted(docs, key=lambda d: d.get('uploaded_at', ''), reverse=True)
    return [d for d in docs if d.get('status') == 'active']


def get_document(doc_id: str) -> dict | None:
    return next((d for d in _load().get('documents', []) if d.get('doc_id') == doc_id), None)


def find_active_by_key(doc_key: str) -> dict | None:
    """按归一化文档名查找当前生效版本（用于判定「同名新版本上传」）。"""
    return next((d for d in _load().get('documents', [])
                if d.get('doc_key') == doc_key and d.get('status') == 'active'), None)


def find_by_hash(file_hash: str) -> dict | None:
    return next((d for d in _load().get('documents', []) if d.get('file_hash') == file_hash), None)


def register(*, filename: str, file_hash: str, size_bytes: int, chunk_count: int,
             strategy: str, version_override: str = '') -> dict:
    """登记一次上传；若同 doc_key 已有生效版本，先把旧版本标记为 superseded。

    注意：这里只改台账状态，**删除旧片段的动作由 rag 层执行**（delete_document_chunks），
    保证台账与向量库两步都成功后再提交，避免出现台账说旧版失效但库里还有旧片段。
    """
    with _LOCK:
        data = _load()
        docs = data.setdefault('documents', [])
        doc_key, version_label = parse_version(filename)
        if version_override:
            version_label = version_override
        previous = next((d for d in docs
                          if d.get('doc_key') == doc_key and d.get('status') == 'active'
                          and d.get('file_hash') != file_hash), None)
        now = datetime.now().astimezone().isoformat(timespec='seconds')
        # 文档 ID 取内容哈希前 12 位：天然唯一、重复上传自动幂等，且与片段 ID 前缀一致，便于核对
        doc_id = 'doc-' + file_hash[:12]
        # 同一内容曾登记过（例如删除后重传）则复用原记录，不产生重复版本
        existing = next((d for d in docs if d.get('doc_id') == doc_id), None)
        if existing:
            existing.update({'status': 'active', 'chunk_count': chunk_count, 'strategy': strategy,
                             'uploaded_at': now, 'superseded_by': None, 'superseded_at': None})
            _save(data)
            return {'record': existing, 'replaced': previous}
        record = {
            'doc_id': doc_id,
            'filename': filename,
            'doc_key': doc_key,
            'version': version_label,
            'version_number': len([d for d in docs if d.get('doc_key') == doc_key]) + 1,
            'file_hash': file_hash,
            'size_bytes': size_bytes,
            'chunk_count': chunk_count,
            'strategy': strategy,
            'uploaded_at': now,
            'status': 'active',
            'superseded_by': None,
            'superseded_at': None,
        }
        if previous:
            previous['status'] = 'superseded'
            previous['superseded_by'] = doc_id
            previous['superseded_at'] = now
            record['replaces'] = previous['doc_id']
        docs.append(record)
        _save(data)
        return {'record': record, 'replaced': previous}


def mark_removed(doc_id: str) -> None:
    """单文档删除后从台账移除该记录，并把指向它的 superseded_by 清空。"""
    with _LOCK:
        data = _load()
        docs = data.get('documents', [])
        data['documents'] = [d for d in docs if d.get('doc_id') != doc_id]
        for d in data['documents']:
            if d.get('superseded_by') == doc_id:
                d['superseded_by'] = None
        _save(data)


def reactivate(doc_id: str, chunk_count: int) -> dict | None:
    """回滚：把某历史版本重新置为 active，并让当前生效版本退位。"""
    with _LOCK:
        data = _load()
        docs = data.get('documents', [])
        target = next((d for d in docs if d.get('doc_id') == doc_id), None)
        if not target:
            return None
        for d in docs:
            if d.get('doc_key') == target.get('doc_key') and d.get('status') == 'active':
                d['status'] = 'superseded'
                d['superseded_by'] = doc_id
                d['superseded_at'] = datetime.now().astimezone().isoformat(timespec='seconds')
        target['status'] = 'active'
        target['superseded_by'] = None
        target['superseded_at'] = None
        target['chunk_count'] = chunk_count
        _save(data)
        return target


def reset() -> None:
    """清空台账（清空整个知识库时调用）。"""
    with _LOCK:
        _save({'documents': [], 'next_id': 1})
