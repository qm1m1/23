# -*- coding: utf-8 -*-
"""
@project: UAV_Semantic_Detection_System
@Author: qmm
@file: common/api_config.py
@date: 2026-08-25
@desc: OpenAI-compatible API configuration management.

读取优先级：
    1. 环境变量（如 DEEPSEEK_API_KEY）
    2. 本地配置文件 api_config.json（项目根目录，由网页「API 配置」界面写入）
    3. 未配置

说明：api_config.json 不应提交到 git（含密钥），请加入 .gitignore。
"""

import json
import os
import sys
from pathlib import Path


def _runtime_root():
    """Keep user API configuration outside PyInstaller's read-only payload."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


PROJECT_ROOT = _runtime_root()
CONFIG_FILE = PROJECT_ROOT / "api_config.json"

# 默认模型（Claude 轻量快模型，适合高频抽帧推理）
DEFAULT_MODEL = "deepseek-v4-flash"

# 默认服务地址（DeepSeek OpenAI 兼容接口）
DEFAULT_BASE_URL = "https://api.deepseek.com"

# 单次调用输出 token 上限（模型回复长度），过大易超时/浪费，过小结论被截断
DEFAULT_MAX_TOKENS = 512

# 单次调用输入 token 上限（提示词长度），超过会按字符近似截断，防止成本失控
DEFAULT_MAX_INPUT_TOKENS = 2048
DEFAULT_TIMEOUT_SECONDS = 20.0
DEFAULT_TEMPERATURE = 0.3
DEFAULT_TOP_P = 1.0
DEFAULT_MAX_RETRIES = 1

PROVIDER_PRESETS = [
    {"id": "deepseek", "name": "DeepSeek", "base_url": "https://api.deepseek.com", "model": "deepseek-chat"},
    {"id": "openai", "name": "OpenAI", "base_url": "https://api.openai.com/v1", "model": "gpt-4.1-mini"},
    {"id": "siliconflow", "name": "SiliconFlow", "base_url": "https://api.siliconflow.cn/v1", "model": "deepseek-ai/DeepSeek-V3"},
    {"id": "custom", "name": "自定义 OpenAI 兼容服务", "base_url": "", "model": ""},
]


def _load_config():
    """读取本地配置文件，返回 dict；文件不存在或损坏时返回空 dict。"""
    if not CONFIG_FILE.exists():
        return {}
    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError):
        return {}


def _save_config(data):
    """Atomically write local configuration."""
    CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
    temp_file = CONFIG_FILE.with_suffix(f".{os.getpid()}.tmp")
    with open(temp_file, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(temp_file, CONFIG_FILE)


def get_deepseek_api_key():
    """Read the API key from the environment first, then local config."""
    env_key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    if env_key:
        return env_key

    return _load_config().get("deepseek_api_key", "").strip()


def get_deepseek_base_url():
    """获取 Claude 服务地址：优先本地配置，否则用默认值。"""
    return _load_config().get("deepseek_base_url", "").strip() or DEFAULT_BASE_URL


def get_deepseek_model():
    """获取 Claude 模型 ID：优先本地配置，否则用默认值。"""
    return _load_config().get("deepseek_model", "").strip() or DEFAULT_MODEL


def set_deepseek_base_url(base_url):
    """保存 Claude 服务地址到本地配置文件。"""
    data = _load_config()
    data["deepseek_base_url"] = base_url.strip()
    _save_config(data)


def set_deepseek_api_key(api_key):
    """保存 Claude API Key 到本地配置文件。"""
    data = _load_config()
    data["deepseek_api_key"] = api_key.strip()
    _save_config(data)


def clear_deepseek_api_key():
    """Remove the file-based key; environment variables remain untouched."""
    data = _load_config()
    data.pop("deepseek_api_key", None)
    _save_config(data)


def set_deepseek_model(model):
    """保存 Claude 模型 ID 到本地配置文件。"""
    data = _load_config()
    data["deepseek_model"] = model.strip()
    _save_config(data)


def get_deepseek_max_tokens():
    """获取单次调用输出 token 上限，配置缺失或非法时回退默认值。"""
    raw = _load_config().get("deepseek_max_tokens", DEFAULT_MAX_TOKENS)
    try:
        value = int(raw)
        return value if value > 0 else DEFAULT_MAX_TOKENS
    except (TypeError, ValueError):
        return DEFAULT_MAX_TOKENS


def get_deepseek_max_input_tokens():
    """获取单次调用输入 token 上限，0 表示不限制。"""
    raw = _load_config().get("deepseek_max_input_tokens", DEFAULT_MAX_INPUT_TOKENS)
    try:
        return int(raw)
    except (TypeError, ValueError):
        return DEFAULT_MAX_INPUT_TOKENS


def set_deepseek_max_tokens(value):
    """保存输出 token 上限到本地配置文件。"""
    try:
        value = max(1, int(value))
    except (TypeError, ValueError):
        value = DEFAULT_MAX_TOKENS
    data = _load_config()
    data["deepseek_max_tokens"] = value
    _save_config(data)


def set_deepseek_max_input_tokens(value):
    """保存输入 token 上限到本地配置文件，0 表示不限制。"""
    try:
        value = max(0, int(value))
    except (TypeError, ValueError):
        value = DEFAULT_MAX_INPUT_TOKENS
    data = _load_config()
    data["deepseek_max_input_tokens"] = value
    _save_config(data)


def get_deepseek_timeout_seconds():
    raw = _load_config().get("deepseek_timeout_seconds", DEFAULT_TIMEOUT_SECONDS)
    try:
        return min(120.0, max(1.0, float(raw)))
    except (TypeError, ValueError):
        return DEFAULT_TIMEOUT_SECONDS


def set_deepseek_timeout_seconds(value):
    try:
        value = min(120.0, max(1.0, float(value)))
    except (TypeError, ValueError):
        value = DEFAULT_TIMEOUT_SECONDS
    data = _load_config()
    data["deepseek_timeout_seconds"] = value
    _save_config(data)


def get_deepseek_temperature():
    raw = _load_config().get("deepseek_temperature", DEFAULT_TEMPERATURE)
    try:
        return min(2.0, max(0.0, float(raw)))
    except (TypeError, ValueError):
        return DEFAULT_TEMPERATURE


def set_deepseek_temperature(value):
    try:
        value = min(2.0, max(0.0, float(value)))
    except (TypeError, ValueError):
        value = DEFAULT_TEMPERATURE
    data = _load_config()
    data["deepseek_temperature"] = value
    _save_config(data)


def get_api_provider():
    return _load_config().get("api_provider", "deepseek").strip() or "deepseek"


def get_api_connection_name():
    return _load_config().get("api_connection_name", "默认语义服务").strip() or "默认语义服务"


def get_deepseek_top_p():
    try:
        return min(1.0, max(0.0, float(_load_config().get("deepseek_top_p", DEFAULT_TOP_P))))
    except (TypeError, ValueError):
        return DEFAULT_TOP_P


def get_deepseek_max_retries():
    try:
        return min(5, max(0, int(_load_config().get("deepseek_max_retries", DEFAULT_MAX_RETRIES))))
    except (TypeError, ValueError):
        return DEFAULT_MAX_RETRIES


def get_deepseek_organization():
    return _load_config().get("deepseek_organization", "").strip()


def update_api_config(values):
    """Persist a validated API connection in one atomic write."""
    data = _load_config()
    for key, value in values.items():
        if value is None:
            data.pop(key, None)
        else:
            data[key] = value
    _save_config(data)


def get_config_summary():
    """
    返回当前配置的脱敏摘要，用于网页展示（不泄露完整密钥）。

    :return: dict，例如 {"deepseek_api_key_masked": "sk-****abcd",
                          "deepseek_has_key": true,
                          "deepseek_model": "...",
                          "deepseek_base_url": "..."}
    """
    env_key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    file_key = _load_config().get("deepseek_api_key", "").strip()
    key = env_key or file_key

    masked = ""
    if key:
        if len(key) > 8:
            masked = f"{key[:4]}****{key[-4:]}"
        else:
            masked = "****"

    return {
        "deepseek_api_key_masked": masked,
        "deepseek_has_key": bool(key),
        "deepseek_key_source": "environment" if env_key else ("file" if file_key else "missing"),
        "deepseek_model": get_deepseek_model(),
        "deepseek_base_url": get_deepseek_base_url(),
        "deepseek_max_tokens": get_deepseek_max_tokens(),
        "deepseek_max_input_tokens": get_deepseek_max_input_tokens(),
        "deepseek_timeout_seconds": get_deepseek_timeout_seconds(),
        "deepseek_temperature": get_deepseek_temperature(),
        "deepseek_top_p": get_deepseek_top_p(),
        "deepseek_max_retries": get_deepseek_max_retries(),
        "deepseek_organization": get_deepseek_organization(),
        "provider": get_api_provider(),
        "connection_name": get_api_connection_name(),
        "provider_presets": PROVIDER_PRESETS,
    }
