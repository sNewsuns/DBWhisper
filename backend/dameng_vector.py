"""达梦 DM9 原生 VECTOR 向量存储适配器。

为什么不用外部向量库：
- DM9 内核原生支持 VECTOR(dim, FLOAT32) 类型、TO_VECTOR 构造函数、
  VECTOR_DISTANCE 距离函数与 HNSW/IVFFLAT 向量索引，
  可以把知识片段与向量放在同一张表里，不再额外维护 Chroma/Milvus。

关键口径（按达梦官方《DM9-向量数据开发指南》）：
- 建表：EMB VECTOR(512, FLOAT32)，维度与本地 BGE-small-zh 模型一致，必须显式写维度。
- 写入：TO_VECTOR('[0.1, 0.2, ...]', 512, FLOAT32)，字符串字面量隐式转换。
- 检索：VECTOR_DISTANCE(emb, TO_VECTOR(?, 512, FLOAT32), COSINE)，
  余弦距离越小越相似，相似度 = 1 - 距离；metric 名不要加引号。
- 取前 K 条：FETCH FIRST N ROWS ONLY（DM9 标准语法）。
- HNSW 索引为可选项：默认精确检索（建库/灌数快、召回稳定），
  数据量大时可在设置页开启 CREATE VECTOR INDEX。

连接驱动：dmPython（随达梦安装目录 drivers/python 提供，本项目的虚拟环境已装入该驱动）。
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from langchain_core.documents import Document

from .config import get_settings
from .schemas import Settings

# 标识符白名单：模式名、表名只允许字母数字下划线，杜绝 SQL 注入
_IDENT_RE = re.compile(r'^[A-Za-z_][A-Za-z0-9_]*$')

# dmPython 的 local_code 本地编码枚举：1 = UTF-8，2 = GBK（Windows 中文环境默认值）。
# 不显式指定时驱动会用系统 GBK 编码 SQL 与绑定参数，文档正文里的 ©、emoji、生僻字等
# 非 GBK 字符会在 cursor.execute() 抛 UnicodeEncodeError('gbk' codec ...)。
# 达梦建库默认 UNICODE_FLAG=1（服务端 UTF-8），统一用 1 可保证中文与特殊字符无损写入。
_DM_LOCAL_CODE_UTF8 = 1


def dm_connect(dmPython, **kwargs):
    """统一以 UTF-8 本地编码建立达梦连接，并兼容不支持 local_code 的老版本驱动。"""
    try:
        return dmPython.connect(local_code=_DM_LOCAL_CODE_UTF8, **kwargs)
    except (TypeError, ValueError):
        # 老驱动不认识 local_code：退回默认编码（中文可用，个别特殊符号可能受限）
        return dmPython.connect(**kwargs)


def _quote_ident(name: str) -> str:
    """安全转义达梦标识符（双引号包裹，内部双引号翻倍）。"""
    if not _IDENT_RE.match(name or ''):
        raise ValueError(f'达梦模式名/表名不合法：{name!r}，仅允许字母、数字和下划线')
    return '"' + name.upper() + '"'


def _to_text(value: Any) -> str:
    """达梦 CLOB 可能返回LOB对象或 bytes，统一转成 Python 字符串。"""
    if value is None:
        return ''
    if isinstance(value, str):
        return value
    if isinstance(value, bytes):
        return value.decode('utf-8', errors='replace')
    if hasattr(value, 'read'):
        data = value.read()
        return _to_text(data)
    return str(value)


def _fmt_vector(vec: list[float]) -> str:
    """把浮点向量格式化为达梦 TO_VECTOR 可接受的字符串，保留 6 位小数控制体积。"""
    return '[' + ','.join(f'{float(x):.6f}' for x in vec) + ']'


class DamengVectorStore:
    """基于 dmPython 的达梦 DM9 向量表，对外提供与 LangChain VectorStore 兼容的最小接口。"""

    def __init__(self, embedding, settings: Settings | None = None):
        self.embedding = embedding
        self.settings = settings or get_settings()
        self.host = self.settings.dameng_host
        self.port = self.settings.dameng_port
        self.user = self.settings.dameng_user
        self.password = self.settings.dameng_password
        self.schema = _quote_ident(self.settings.dameng_schema)
        self.table = _quote_ident(self.settings.dameng_table)
        self.dim = getattr(embedding, 'dimension', 512)
        self.full_table = f'{self.schema}.{self.table}'
        # 首次使用时建立连接并确保表存在（惰性初始化，避免仅读取设置时报错）
        self.conn = None
        self._ensure_ready()

    def _connect(self):
        """建立 dmPython 连接（UTF-8 本地编码，避免 GBK 编码特殊字符报错）。"""
        try:
            import dmPython
        except ImportError as exc:
            raise ValueError(
                '未安装达梦 Python 驱动 dmPython。请从达梦安装目录 drivers/python 安装，'
                '或将 dmPython 及配套 dm*.dll 复制到项目虚拟环境后重试。'
            ) from exc
        if not self.password:
            raise ValueError('使用达梦向量库前，请在「系统设置 → 达梦向量库」填写数据库密码')
        return dm_connect(
            dmPython,
            user=self.user, password=self.password, server=self.host, port=self.port,
        )

    def _ensure_ready(self):
        """连接数据库，必要时建表与可选向量索引。"""
        self.conn = self._connect()
        try:
            cur = self.conn.cursor()
            # 通过 USER_TABLES 判断表是否已存在，避免 CREATE TABLE 报错
            cur.execute(
                'SELECT COUNT(*) FROM USER_TABLES WHERE TABLE_NAME = ?',
                (self.settings.dameng_table.upper(),),
            )
            exists = int(cur.fetchone()[0] or 0) > 0
            if not exists:
                self._create_table(cur)
            cur.close()
            self.conn.commit()
        except Exception:
            try:
                self.conn.close()
            except Exception:
                pass
            self.conn = None
            raise

    def _create_table(self, cur):
        """创建知识向量表，字段包含主键、正文、元数据 JSON 和 VECTOR 向量列。"""
        sql = (
            f'CREATE TABLE {self.full_table} ('
            f'"ID" VARCHAR(128) NOT NULL PRIMARY KEY, '
            f'"CONTENT" CLOB, '
            f'"METADATA" CLOB, '
            f'"EMB" VECTOR({self.dim}, FLOAT32)'
            f')'
        )
        cur.execute(sql)
        # 可选 HNSW 向量索引：数据量小时不必建，批量导入后再开启更划算
        if self.settings.dameng_vector_index:
            idx_name = _quote_ident('VIDX_' + self.settings.dameng_table)
            cur.execute(
                f'CREATE VECTOR INDEX {idx_name} ON {self.full_table}("EMB") '
                'ORGANIZATION NEIGHBOR GRAPH DISTANCE COSINE '
                'WITH TARGET ACCURACY 90 PARAMETERS(TYPE HNSW, NEIGHBOR 5, EFCONSTRUCTION 15)'
            )

    def close(self):
        """关闭连接（进程退出或重置配置时调用）。"""
        if self.conn is not None:
            try:
                self.conn.close()
            except Exception:
                pass
            self.conn = None

    def _execute(self, sql: str, params: tuple | None = None):
        """执行一条 SQL 并返回 cursor，异常时回滚以保持连接可用。"""
        if self.conn is None:
            self.conn = self._connect()
        cur = self.conn.cursor()
        try:
            cur.execute(sql, params or ())
            return cur
        except Exception:
            try:
                self.conn.rollback()
            except Exception:
                pass
            cur.close()
            raise

    def add_documents(self, documents: list[Document], ids: list[str] | None = None) -> list[str]:
        """将文档片段批量向量化并写入达梦表（同 ID 覆盖，保证重复上传幂等）。"""
        if not documents:
            return []
        doc_ids = ids or [f'doc-{i}' for i in range(len(documents))]
        vectors = self.embedding.embed_documents([d.page_content for d in documents])
        for doc_id, doc, vec in zip(doc_ids, documents, vectors):
            meta = json.dumps(doc.metadata or {}, ensure_ascii=False)
            # 先删后插实现 upsert：dmPython 对 CLOB + VECTOR 混合更新支持不稳定
            c = self._execute(f'DELETE FROM {self.full_table} WHERE "ID" = ?', (doc_id,))
            c.close()
            sql = (
                f'INSERT INTO {self.full_table} ("ID", "CONTENT", "METADATA", "EMB") '
                f'VALUES (?, ?, ?, TO_VECTOR(?, {self.dim}, FLOAT32))'
            )
            c = self._execute(sql, (doc_id, doc.page_content, meta, _fmt_vector(vec)))
            c.close()
        self.conn.commit()
        return doc_ids

    def similarity_search_with_relevance_scores(self, query: str, k: int = 4) -> list[tuple[Document, float]]:
        """按余弦距离做 Top-K 相似检索，返回 (Document, 0~1 相似度) 列表。"""
        k = max(1, min(100, int(k)))
        qvec = self.embedding.embed_query(query)
        vec_literal = _fmt_vector(qvec)
        # 相似度 = 1 - 余弦距离；ORDER BY 显式使用距离函数避免别名兼容问题
        sql = (
            f'SELECT "ID", "CONTENT", "METADATA", '
            f'1 - VECTOR_DISTANCE("EMB", TO_VECTOR(?, {self.dim}, FLOAT32), COSINE) AS "SIM" '
            f'FROM {self.full_table} '
            f'ORDER BY VECTOR_DISTANCE("EMB", TO_VECTOR(?, {self.dim}, FLOAT32), COSINE) ASC '
            f'FETCH FIRST {k} ROWS ONLY'
        )
        cur = self._execute(sql, (vec_literal, vec_literal))
        rows = cur.fetchall()
        cur.close()
        results = []
        for row in rows:
            doc_id, content, meta_raw, sim = row[0], _to_text(row[1]), _to_text(row[2]), row[3]
            try:
                metadata = json.loads(meta_raw) if meta_raw else {}
            except (json.JSONDecodeError, TypeError):
                metadata = {}
            metadata['id'] = doc_id
            results.append((Document(page_content=content, metadata=metadata), float(sim or 0)))
        return results

    def similarity_search(self, query: str, k: int = 4) -> list[Document]:
        """只返回文档的便捷方法（与 LangChain 接口对齐）。"""
        return [doc for doc, _ in self.similarity_search_with_relevance_scores(query, k)]

    def get(self, where: dict | None = None, include: list[str] | None = None) -> dict:
        """按 metadata 条件读取记录，供重复上传去重与统计使用。"""
        sql = f'SELECT "ID", "CONTENT", "METADATA" FROM {self.full_table}'
        cur = self._execute(sql)
        rows = cur.fetchall()
        cur.close()
        ids, metadatas = [], []
        for row in rows:
            try:
                meta = json.loads(_to_text(row[2]) or '{}')
            except (json.JSONDecodeError, TypeError):
                meta = {}
            if where and any(meta.get(key) != val for key, val in where.items()):
                continue
            ids.append(str(row[0]))
            metadatas.append(meta)
        return {'ids': ids, 'metadatas': metadatas}

    def get_chunks(self, ids: list[str]) -> list[dict]:
        """按片段 ID 批量取回正文与元数据，供「切片清单」人工核对使用。"""
        out = []
        for start in range(0, len(ids), 200):
            batch = [str(x) for x in ids[start:start + 200]]
            if not batch:
                continue
            marks = ','.join('?' for _ in batch)
            cur = self._execute(
                f'SELECT "ID", "CONTENT", "METADATA" FROM {self.full_table} WHERE "ID" IN ({marks})',
                tuple(batch))
            rows = cur.fetchall()
            cur.close()
            for row in rows:
                try:
                    meta = json.loads(_to_text(row[2]) or '{}')
                except (json.JSONDecodeError, TypeError):
                    meta = {}
                out.append({'id': str(row[0]), 'content': _to_text(row[1]), 'metadata': meta})
        return out

    def all_contents(self) -> list[str]:
        """读取全库片段正文，用于整库切片质量体检（不返回向量，开销可控）。"""
        cur = self._execute(f'SELECT "CONTENT" FROM {self.full_table}')
        rows = cur.fetchall()
        cur.close()
        return [_to_text(row[0]) for row in rows]

    def delete(self, ids: list[str]):
        """按片段 ID 批量删除（单文档删除 / 旧版本下线用），分批避免 SQL 参数过多。"""
        if not ids:
            return
        for start in range(0, len(ids), 200):
            batch = [str(x) for x in ids[start:start + 200]]
            marks = ','.join('?' for _ in batch)
            cur = self._execute(f'DELETE FROM {self.full_table} WHERE "ID" IN ({marks})', tuple(batch))
            cur.close()
        self.conn.commit()

    def stats(self) -> dict:
        """统计知识库文档数与片段数。"""
        cur = self._execute(f'SELECT "METADATA" FROM {self.full_table}')
        rows = cur.fetchall()
        cur.close()
        hashes = set()
        for row in rows:
            try:
                meta = json.loads(_to_text(row[0]) or '{}')
                if meta.get('file_hash'):
                    hashes.add(meta['file_hash'])
            except (json.JSONDecodeError, TypeError):
                pass
        return {'document_count': len(hashes), 'chunk_count': len(rows), 'db_type': 'dameng'}

    def delete_collection(self):
        """清空知识表（DROP 后重建，保留表结构以便后续写入）。"""
        self.close()
        self.conn = self._connect()
        try:
            cur = self.conn.cursor()
            cur.execute(f'DROP TABLE IF EXISTS {self.full_table}')
            cur.close()
            self.conn.commit()
            self._ensure_ready()
        except Exception:
            self.close()
            raise

    @staticmethod
    def test_connection(settings: Settings | None = None) -> dict:
        """测试达梦连接与 DM9 向量能力，返回版本信息供设置页展示。"""
        settings = settings or get_settings()
        store = None
        try:
            # 直接用轻量探测，不依赖本地模型是否加载
            store = DamengVectorStore.__new__(DamengVectorStore)
            store.settings = settings
            store.host, store.port = settings.dameng_host, settings.dameng_port
            store.user, store.password = settings.dameng_user, settings.dameng_password
            store.schema = _quote_ident(settings.dameng_schema)
            store.table = _quote_ident(settings.dameng_table)
            store.full_table = f'{store.schema}.{store.table}'
            store.dim = 512
            store.conn = None
            store.conn = store._connect()
            cur = store.conn.cursor()
            cur.execute('SELECT BANNER FROM V$VERSION')
            row = cur.fetchone()
            version = _to_text(row[0]) if row else ''
            cur.close()
            cur = store.conn.cursor()
            cur.execute('SELECT COUNT(*) FROM USER_TAB_COLUMNS WHERE TABLE_NAME = ?',
                        (settings.dameng_table.upper(),))
            ready = int(cur.fetchone()[0] or 0) > 0
            cur.close()
            store.close()
            return {'ok': True, 'version': version, 'table_ready': ready,
                    'message': f'达梦连接成功：{version[:80]}'}
        except Exception as exc:
            if store is not None:
                store.close()
            raise ValueError(f'达梦连接失败：{exc}') from exc
