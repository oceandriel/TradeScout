"""Lightweight OpenAI-compatible HTTP client using requests."""

from __future__ import annotations

import json
import re
from typing import Any

import requests


class LLMError(RuntimeError):
    """Raised when an LLM API call fails."""


class LLMClient:
    """Minimal client supporting OpenAI, DeepSeek, DashScope, Gemini, OpenRouter, Ollama, etc."""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        temperature: float = 0.2,
        timeout: int = 45,
    ) -> None:
        self.base_url = (base_url or "https://api.openai.com/v1").strip().rstrip("/")
        self.api_key = (api_key or "").strip()
        self.model = (model or "gpt-4o-mini").strip()
        self.temperature = float(temperature)
        self.timeout = timeout

    @classmethod
    def from_settings(cls, settings: dict[str, Any]) -> "LLMClient":
        return cls(
            base_url=str(settings.get("llm_base_url") or "https://api.openai.com/v1"),
            api_key=str(settings.get("llm_api_key") or ""),
            model=str(settings.get("llm_model") or "gpt-4o-mini"),
            temperature=float(settings.get("llm_temperature", 0.2)),
        )

    def is_configured(self) -> bool:
        """Return True if an endpoint & model are ready (local Ollama may omit API key)."""
        if not self.base_url or not self.model:
            return False
        is_local = "localhost" in self.base_url or "127.0.0.1" in self.base_url
        return bool(self.api_key) or is_local

    def chat(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float | None = None,
        max_tokens: int = 1800,
    ) -> str:
        if not self.is_configured():
            raise LLMError("LLM 未配置完整，请在「系统设置」中填写 Base URL、模型和 API Key。")

        endpoint = f"{self.base_url}/chat/completions"
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": self.temperature if temperature is None else temperature,
            "max_tokens": max_tokens,
        }

        try:
            resp = requests.post(
                endpoint,
                headers=headers,
                json=payload,
                timeout=self.timeout,
            )
        except requests.RequestException as exc:
            raise LLMError(f"LLM 网络请求失败: {exc}") from exc

        if resp.status_code in (401, 403):
            raise LLMError("LLM API Key 无效或无权限，请检查「系统设置」。")
        if resp.status_code == 429:
            raise LLMError("LLM API 请求频率或配额超限 (HTTP 429)。")
        if resp.status_code >= 400:
            raise LLMError(f"LLM API 错误 (HTTP {resp.status_code}): {resp.text[:250]}")

        try:
            data = resp.json()
            content = data["choices"][0]["message"]["content"]
            return str(content or "").strip()
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise LLMError(f"无法解析 LLM 响应结构: {exc}") from exc

    def chat_json(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float | None = None,
        max_tokens: int = 2000,
    ) -> Any:
        """Call chat() and parse JSON object/array from response (stripping markdown fences)."""
        raw = self.chat(messages, temperature=temperature, max_tokens=max_tokens)
        return parse_json_response(raw)

    def test_connection(self) -> tuple[bool, str]:
        try:
            reply = self.chat(
                [{"role": "user", "content": "Reply with only: OK"}],
                temperature=0.0,
                max_tokens=20,
            )
            return True, f"LLM ({self.model}) 连接成功，响应: {reply[:40]}"
        except LLMError as exc:
            return False, str(exc)


def parse_json_response(raw: str) -> Any:
    """Extract JSON object or array even if wrapped in ```json markdown blocks."""
    cleaned = (raw or "").strip()
    fence_match = re.search(r"```(?:json)?\s*([\s\S]*?)```", cleaned, re.IGNORECASE)
    if fence_match:
        cleaned = fence_match.group(1).strip()

    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        # Try finding the outermost JSON array or object
        for open_ch, close_ch in (("[", "]"), ("{", "}")):
            start = cleaned.find(open_ch)
            end = cleaned.rfind(close_ch)
            if start != -1 and end > start:
                try:
                    return json.loads(cleaned[start : end + 1])
                except json.JSONDecodeError:
                    pass
        raise LLMError("LLM 未返回有效 JSON 格式。")
