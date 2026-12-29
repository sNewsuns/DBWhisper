"""项目内置本地 Embedding 实现。

设计目标：
1. 模型文件随项目放在 models/bge-small-zh-v1.5/ 下，运行时完全离线，不调用任何外部 Embedding API。
2. 推理只依赖已安装的 onnxruntime + numpy，分词用纯 Python 实现标准 BERT WordPiece，
   不依赖 torch / sentence-transformers / tokenizers（避免版本差异和GB级依赖）。
3. 对外实现 LangChain 的 Embeddings 接口（embed_documents / embed_query），
   因此可直接被 Chroma、FAISS 以及本项目自研的达梦向量存储复用。

模型信息：
- 基座：BAAI/bge-small-zh-v1.5（中文句向量，MIT 协议）
- 导出：ONNX INT8 量化单文件 model_qint8.onnx（约 24 MB）
- 维度：512，池化：CLS 向量 + L2 归一化，与达梦 DM9 的 VECTOR(512, FLOAT32) 对齐
"""

from __future__ import annotations

import json
import re
import unicodedata
from functools import lru_cache
from pathlib import Path

import numpy as np
from langchain_core.embeddings import Embeddings

from .config import get_settings
from .schemas import Settings

# 项目根目录（backend/ 的上一级）
ROOT = Path(__file__).resolve().parent.parent

# BGE 系列官方建议：短查询检索长文本时给查询加前缀，文档侧不加，可提升召回率
BGE_QUERY_PREFIX = '为这个句子生成表示以用于检索相关文章：'

# BertPreTokenizer 的切分正则：中文按单字切，英文/数字按字母数字串切，其余按空白切
_BERT_SPLIT_RE = re.compile(r"[^\w\u4e00-\u9fff\u3400-\u4dbf]|_(?=\w)")

# 需要视为“中文字符”单独切分的 Unicode 区段（与 tokenizers 的 BertPreTokenizer 一致）
_CJK_RANGES = (
    (0x3400, 0x4DBF),   # CJK 扩展 A
    (0x4E00, 0x9FFF),   # CJK 基本区
    (0xF900, 0xFAFF),   # CJK 兼容表意文字
    (0x3040, 0x30FF),   # 日文假名
    (0xAC00, 0xD7AF),   # 韩文音节
    (0x20000, 0x2FA1F), # CJK 扩展 B~F
)


def _is_chinese_char(ch: str) -> bool:
    """判断单字符是否属于中日韩文字区段，需要按字切分。"""
    code = ord(ch)
    return any(start <= code <= end for start, end in _CJK_RANGES)


def _clean_text(text: str) -> str:
    """BERT 标准文本清洗：去除控制字符，合并空白。"""
    chars = []
    for ch in text:
        code = ord(ch)
        if code in (9, 10, 13) or code >= 32:
            chars.append(ch)
        else:
            chars.append(' ')
    return ' '.join(''.join(chars).split())


def _basic_tokenize(text: str, do_lower_case: bool = False) -> list[str]:
    """BERT 基础分词：中文逐字、英文数字按词切分，保留标点作为词边界。"""
    tokens: list[str] = []
    buf: list[str] = []
    for ch in text:
        if _is_chinese_char(ch):
            if buf:
                tokens.append(''.join(buf))
                buf = []
            tokens.append(ch)
        elif ch.isspace():
            if buf:
                tokens.append(''.join(buf))
                buf = []
        elif ch.isalnum() or ch in ('_', '-', "'"):
            # 与 tokenizers 的 BertPreTokenizer 对齐：标点整体切分，字母数字连成串
            buf.append(ch.lower() if do_lower_case else ch)
        else:
            if buf:
                tokens.append(''.join(buf))
                buf = []
            tokens.append(ch.lower() if do_lower_case else ch)
    if buf:
        tokens.append(''.join(buf))
    return tokens


class _BertWordPiece:
    """纯 Python 版 WordPiece 分词器，读取项目内 tokenizer.json / vocab.txt。"""

    def __init__(self, model_dir: Path, max_length: int = 256):
        self.max_length = max_length
        tokenizer_json = model_dir / 'tokenizer.json'
        vocab_txt = model_dir / 'vocab.txt'
        if tokenizer_json.exists():
            data = json.loads(tokenizer_json.read_text(encoding='utf-8'))
            self.vocab: dict[str, int] = data['model']['vocab']
            normalizer = data.get('normalizer') or {}
            self.do_lower_case = bool(normalizer.get('lowercase', False))
        elif vocab_txt.exists():
            self.vocab = {line.strip(): i for i, line in enumerate(vocab_txt.read_text(encoding='utf-8').splitlines())}
            self.do_lower_case = False
        else:
            raise FileNotFoundError(f'本地模型目录缺少 tokenizer.json / vocab.txt：{model_dir}')

        self.unk_id = self.vocab.get('[UNK]', 100)
        self.cls_id = self.vocab.get('[CLS]', 101)
        self.sep_id = self.vocab.get('[SEP]', 102)
        self.pad_id = self.vocab.get('[PAD]', 0)
        self.max_input_chars_per_word = 100

    def _wordpiece(self, token: str) -> list[int]:
        """把一个词拆成若干子词；超长或无法拆分的词返回 [UNK]。"""
        if len(token) > self.max_input_chars_per_word:
            return [self.unk_id]
        start = 0
        sub_tokens: list[int] = []
        while start < len(token):
            end = len(token)
            cur_id = None
            # 贪心最长匹配，## 表示接续子词
            while start < end:
                piece = token[start:end]
                if start > 0:
                    piece = '##' + piece
                cand = self.vocab.get(piece)
                if cand is not None:
                    cur_id = cand
                    break
                end -= 1
            if cur_id is None:
                return [self.unk_id]
            sub_tokens.append(cur_id)
            start = end
        return sub_tokens

    def encode(self, text: str) -> list[int]:
        """编码单条文本，输出 [CLS] + token ids + [SEP]，超长截断到 max_length。"""
        cleaned = _clean_text(text)
        ids = [self.cls_id]
        for token in _basic_tokenize(cleaned, self.do_lower_case):
            if len(ids) >= self.max_length - 1:
                break
            remaining = self.max_length - 1 - len(ids)
            ids.extend(self._wordpiece(token)[:remaining])
        ids.append(self.sep_id)
        return ids

    def encode_batch(self, texts: list[str]) -> tuple[np.ndarray, np.ndarray]:
        """批量编码并按批内最长长度右填充，返回 int64 的 input_ids / attention_mask。"""
        encoded = [self.encode(t) for t in texts]
        width = max(len(ids) for ids in encoded)
        # 模型最大位置编码为 512，此处 max_length=256，保证不会越界
        input_ids = np.full((len(encoded), width), self.pad_id, dtype=np.int64)
        attention_mask = np.zeros((len(encoded), width), dtype=np.int64)
        for i, ids in enumerate(encoded):
            input_ids[i, :len(ids)] = ids
            attention_mask[i, :len(ids)] = 1
        return np.ascontiguousarray(input_ids), np.ascontiguousarray(attention_mask)


class LocalOnnxEmbeddings(Embeddings):
    """基于项目内置 ONNX 模型的本地 Embeddings，继承 LangChain Embeddings 抽象基类。

    继承基类而不是仅做鸭子类型，是为了让 FAISS / Chroma 正确识别为 Embeddings 对象
    （FAISS 会把非 Embeddings 实例的可调用对象误判为旧版 embedding 函数）。
    """

    def __init__(self, model_dir: str | Path | None = None, batch_size: int = 16, max_length: int = 256):
        path = Path(model_dir) if model_dir else Path(get_settings().local_model_dir)
        if not path.is_absolute():
            path = ROOT / path
        self.model_dir = path
        self.batch_size = max(1, batch_size)
        self.max_length = max_length
        self.tokenizer = _BertWordPiece(path, max_length=max_length)
        self._dimension = self._load_session()

    def _load_session(self):
        """惰性加载 onnxruntime 推理会话，并探测模型输出维度。"""
        import onnxruntime as ort

        model_file = self.model_dir / 'model_qint8.onnx'
        if not model_file.exists():
            model_file = self.model_dir / 'model.onnx'
        if not model_file.exists():
            raise FileNotFoundError(
                f'本地 Embedding 模型不存在：{model_file}。'
                '请确认 models/bge-small-zh-v1.5/ 目录完整，或在系统设置中切换为外部 API 模式。'
            )
        options = ort.SessionOptions()
        options.log_severity_level = 3  # 抑制 INFO 日志，避免污染后端输出
        self.session = ort.InferenceSession(str(model_file), providers=['CPUExecutionProvider'], sess_options=options)
        # 输出形状为 [batch, seq_len, hidden_size]，hidden_size 即向量维度
        self._dimension = int(self.session.get_outputs()[0].shape[-1])
        return self._dimension

    @property
    def dimension(self) -> int:
        """返回模型输出向量维度（BGE-small-zh 为 512）。"""
        return self._dimension

    def _forward(self, texts: list[str], query: bool = False) -> list[list[float]]:
        """分批执行 ONNX 推理，取 CLS 向量并做 L2 归一化。"""
        if not texts:
            return []
        # 查询侧按 BGE 规范加检索前缀；文档侧保持原文
        prepared = [(BGE_QUERY_PREFIX + t if query else t) for t in texts]
        results: list[list[float]] = []
        for start in range(0, len(prepared), self.batch_size):
            batch = prepared[start:start + self.batch_size]
            input_ids, attention_mask = self.tokenizer.encode_batch(batch)
            token_type_ids = np.zeros_like(input_ids)
            outputs = self.session.run(None, {
                'input_ids': input_ids,
                'attention_mask': attention_mask,
                'token_type_ids': token_type_ids,
            })
            # BGE 使用 [CLS] 位置向量作为句向量；CLS pooling 优于 mean pooling
            hidden = outputs[0][:, 0, :].astype(np.float32)
            norms = np.linalg.norm(hidden, axis=1, keepdims=True)
            hidden = hidden / np.clip(norms, 1e-9, None)
            results.extend(hidden.tolist())
        return results

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        """将文档片段转为向量列表（LangChain Embeddings 接口）。"""
        return self._forward(list(texts), query=False)

    def embed_query(self, text: str) -> list[float]:
        """将用户问题转为单个向量（LangChain Embeddings 接口）。"""
        vectors = self._forward([text], query=True)
        return vectors[0]

    def __repr__(self) -> str:
        return f'LocalOnnxEmbeddings(model_dir={self.model_dir}, dim={self._dimension})'


@lru_cache(maxsize=4)
def _cached_local_embeddings(model_dir: str, batch_size: int, max_length: int) -> LocalOnnxEmbeddings:
    """缓存本地模型实例，避免每次请求都重新加载 ONNX 权重。"""
    return LocalOnnxEmbeddings(model_dir, batch_size=batch_size, max_length=max_length)


def get_embeddings(settings: Settings | None = None) -> LocalOnnxEmbeddings | object:
    """按配置返回 Embedding 实例：默认项目内置本地模型，也可切换为外部 API。"""
    settings = settings or get_settings()
    if settings.embedding_provider == 'local':
        return _cached_local_embeddings(settings.local_model_dir, settings.embedding_batch_size, 256)
    return _api_embeddings(settings)


def _api_embeddings(settings: Settings):
    """外部 OpenAI 兼容 Embedding 服务（保留原有能力，供需要云模型时切换）。"""
    key = settings.embedding_api_key or settings.api_key
    if not key:
        raise ValueError('外部 Embedding 模式需要配置 Embedding API Key，或切换回「本地模型」')
    base = settings.embedding_base_url or settings.base_url
    if not settings.embedding_base_url and any(host in (base or '').lower() for host in ('api.deepseek.com',)):
        raise ValueError('DeepSeek 不提供 Embedding 接口，请单独填写支持 /embeddings 的服务地址，或切换为「本地模型」')
    if settings.llm_provider == 'azure' and settings.azure_embedding_deployment:
        from langchain_openai import AzureOpenAIEmbeddings
        return AzureOpenAIEmbeddings(
            azure_endpoint=base, api_key=key, api_version=settings.azure_api_version,
            azure_deployment=settings.azure_embedding_deployment, chunk_size=settings.embedding_batch_size,
        )
    from langchain_openai import OpenAIEmbeddings
    return OpenAIEmbeddings(
        model=settings.embedding_model, api_key=key, base_url=base or None,
        chunk_size=settings.embedding_batch_size, timeout=settings.timeout, max_retries=settings.max_retries,
    )


def local_model_info(settings: Settings | None = None) -> dict:
    """返回本地 Embedding 模型信息，供前端设置页展示与连通性自检。"""
    settings = settings or get_settings()
    path = Path(settings.local_model_dir)
    if not path.is_absolute():
        path = ROOT / path
    model = path / ('model_qint8.onnx' if (path / 'model_qint8.onnx').exists() else 'model.onnx')
    return {
        'exists': model.exists(),
        'model_file': str(model),
        'size_mb': round(model.stat().st_size / 1024 / 1024, 2) if model.exists() else 0,
        'dimension': 512,
        'provider': settings.embedding_provider,
        'model_name': 'BAAI/bge-small-zh-v1.5 (ONNX INT8)',
    }
