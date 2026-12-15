"""Configuration defaults, secret masking, and runtime path management."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SECRET_FIELDS = frozenset({"serper_api_key", "llm_api_key"})

DEFAULT_SETTINGS: dict[str, Any] = {
    # Search service configuration
    "search_provider": "serper",
    "serper_api_key": "",
    "serper_endpoint": "https://google.serper.dev/search",
    "serper_default_hl": "en",
    "search_results_per_query": 10,
    # LLM configuration (OpenAI-compatible)
    "llm_enabled": True,
    "llm_provider_preset": "openai",
    "llm_base_url": "https://api.openai.com/v1",
    "llm_api_key": "",
    "llm_model": "gpt-4o-mini",
    "llm_temperature": 0.2,
    # Agent & crawler configuration
    "crawl_websites": True,
    "crawl_timeout_seconds": 8,
    "max_sites_to_crawl": 12,
    "max_queries_per_task": 3,
    "search_cache_enabled": True,
    "search_cache_ttl_hours": 168,
}

LLM_PRESETS: list[dict[str, str]] = [
    {
        "id": "openai",
        "name": "OpenAI",
        "base_url": "https://api.openai.com/v1",
        "default_model": "gpt-4o-mini",
    },
    {
        "id": "deepseek",
        "name": "DeepSeek",
        "base_url": "https://api.deepseek.com/v1",
        "default_model": "deepseek-chat",
    },
    {
        "id": "dashscope",
        "name": "通义千问 (DashScope)",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "default_model": "qwen-plus",
    },
    {
        "id": "gemini",
        "name": "Google Gemini (OpenAI 兼容)",
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "default_model": "gemini-2.5-flash",
    },
    {
        "id": "openrouter",
        "name": "OpenRouter",
        "base_url": "https://openrouter.ai/api/v1",
        "default_model": "openai/gpt-4o-mini",
    },
    {
        "id": "ollama",
        "name": "Ollama (本地部署)",
        "base_url": "http://localhost:11434/v1",
        "default_model": "qwen2.5:7b",
    },
    {
        "id": "custom",
        "name": "自定义 OpenAI 兼容接口",
        "base_url": "",
        "default_model": "",
    },
]


@dataclass(frozen=True)
class RuntimeConfig:
    """Process-level server & storage paths (not API secrets)."""

    host: str
    port: int
    data_dir: Path
    db_path: Path


def resolve_runtime_config(
    host: str | None = None,
    port: int | None = None,
    data_dir: str | Path | None = None,
) -> RuntimeConfig:
    """Resolve host, port, and persistent data directory."""
    resolved_host = host or os.environ.get("TRADESCOUT_HOST", "127.0.0.1")
    resolved_port = int(port if port is not None else os.environ.get("TRADESCOUT_PORT", "8080"))

    project_root = Path(__file__).resolve().parent.parent
    raw_data_dir = data_dir or os.environ.get("TRADESCOUT_DATA_DIR") or (project_root / "data")
    resolved_data_dir = Path(raw_data_dir).expanduser().resolve()
    resolved_data_dir.mkdir(parents=True, exist_ok=True)
    if os.name == "posix":
        try:
            os.chmod(resolved_data_dir, 0o700)
        except OSError:
            pass

    db_path = resolved_data_dir / "tradescout.db"
    return RuntimeConfig(
        host=resolved_host,
        port=resolved_port,
        data_dir=resolved_data_dir,
        db_path=db_path,
    )


def mask_secret(value: str) -> str:
    """Mask an API key for safe display in UI and API responses."""
    if not value:
        return ""
    if len(value) <= 8:
        return "*" * len(value)
    return f"{value[:4]}{'*' * min(12, len(value) - 8)}{value[-4:]}"


def is_masked_placeholder(value: str) -> bool:
    """Return True if value looks like a masked placeholder rather than a new key."""
    return bool(value) and ("*" in value)
