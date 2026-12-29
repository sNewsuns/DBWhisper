import json
import os
from pathlib import Path
from .schemas import Settings

CONFIG_PATH = Path(__file__).resolve().parent / 'settings.json'
# 敏感字段在读取配置时脱敏返回，用户留空表示保持原值不变
_SECRET_FIELDS = {'api_key', 'embedding_api_key', 'search_api_key', 'dameng_password'}
_settings: Settings | None = None

def get_settings() -> Settings:
    global _settings
    if _settings is None:
        data = {}
        if CONFIG_PATH.exists():
            try: data = json.loads(CONFIG_PATH.read_text(encoding='utf-8'))
            except (json.JSONDecodeError, OSError): data = {}
        # 支持通过环境变量注入密钥，避免明文写入配置文件
        env_map = {
            'api_key': 'OPENAI_API_KEY',
            'base_url': 'OPENAI_BASE_URL',
            'search_api_key': 'SEARCH_API_KEY',
            'dameng_password': 'DAMENG_PASSWORD',
        }
        for field, env in env_map.items():
            if not data.get(field) and os.getenv(env): data[field] = os.environ[env]
        _settings = Settings(**data)
    return _settings

def save_settings(settings: Settings) -> None:
    CONFIG_PATH.write_text(json.dumps(settings.model_dump(), ensure_ascii=False, indent=2), encoding='utf-8')
    # 配置文件含 API Key / 数据库密码，尽量收紧为仅当前用户可读写。
    # Windows 上 chmod 只能改只读位，属 best-effort，不因权限问题让保存失败。
    try: CONFIG_PATH.chmod(0o600)
    except OSError: pass

def update_settings(data: dict) -> Settings:
    global _settings
    current = get_settings().model_dump()
    for key, value in data.items():
        if key in _SECRET_FIELDS and not value: continue
        current[key] = value
    if current['chunk_overlap'] >= current['chunk_size']:
        raise ValueError('切片重叠必须小于切片大小')
    _settings = Settings(**current)
    save_settings(_settings)
    return _settings

def reset_settings() -> Settings:
    global _settings
    _settings = Settings()
    save_settings(_settings)
    return _settings

def public_settings(settings: Settings | None = None) -> dict:
    settings = settings or get_settings()
    data = settings.model_dump()
    for field in _SECRET_FIELDS: data[field] = ''
    data.update({
        'llm_configured': bool(settings.api_key),
        'search_configured': bool(settings.search_api_key),
        'has_api_key': bool(settings.api_key),
        'has_embedding_key': bool(settings.embedding_api_key),
        'has_search_key': bool(settings.search_api_key),
        'has_dameng_password': bool(settings.dameng_password),
    })
    return data
