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
            choice = data["choices"][0]
            message = choice["message"]
            content = message.get("content")
            if isinstance(content, list):
                content = "".join(
                    str(part.get("text") or "")
                    for part in content
                    if isinstance(part, dict)
                )
            content = str(content or "").strip()
            if not content:
                # 部分推理模型会把内容放在 reasoning_content 中
                content = str(message.get("reasoning_content") or "").strip()
            if not content:
                if choice.get("finish_reason") == "length":
                    raise LLMError("LLM 输出被截断（max_tokens 不足），请重试。")
                raise LLMError("LLM 返回内容为空。")
            return content
        except LLMError:
            raise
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
        try:
            return parse_json_response(raw)
        except LLMError:
            # 模型偶尔夹带解释文字，追加一次更严格的指令后重试
            retry_messages = list(messages) + [
                {"role": "assistant", "content": raw[:1500]},
                {
                    "role": "user",
                    "content": "上一条回复不是合法 JSON。请只输出合法 JSON，不要解释、不要 Markdown 代码块。",
                },
            ]
            retry_raw = self.chat(retry_messages, temperature=0.0, max_tokens=max_tokens)
            return parse_json_response(retry_raw)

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


_MISS = object()
_TRAILING_COMMA_RE = re.compile(r",\s*([}\]])")


def _loads_json_block(text: str) -> Any:
    """Try loading a JSON object/array, tolerating trailing commas."""
    cleaned = (text or "").strip()
    if not cleaned:
        return _MISS
    for candidate in (cleaned, _TRAILING_COMMA_RE.sub(r"\1", cleaned)):
        try:
            value = json.loads(candidate)
        except (json.JSONDecodeError, TypeError, ValueError):
            continue
        if isinstance(value, (dict, list)):
            return value
    return _MISS


def _extract_balanced_json(text: str, start: int) -> str | None:
    """Return the balanced JSON segment starting at text[start], or None."""
    stack: list[str] = []
    in_string = False
    escaped = False
    for index in range(start, len(text)):
        char = text[index]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char in "{[":
            stack.append(char)
        elif char in "}]":
            if not stack:
                return None
            opening = stack.pop()
            if (opening == "{" and char != "}") or (opening == "[" and char != "]"):
                return None
            if not stack:
                return text[start : index + 1]
    return None


def parse_json_response(raw: str) -> Any:
    """Extract a JSON object/array from model output.

    Handles markdown code fences, leading/trailing explanations, trailing commas,
    and reasoning text before the JSON payload.
    """
    cleaned = (raw or "").strip()
    if not cleaned:
        raise LLMError("LLM 返回为空，未生成有效 JSON。")

    blocks = [
        match.group(1).strip()
        for match in re.finditer(r"```(?:json|JSON)?\s*([\s\S]*?)```", cleaned)
    ]
    blocks.append(cleaned)

    for block in blocks:
        value = _loads_json_block(block)
        if value is not _MISS:
            return value

    for block in blocks:
        for index, char in enumerate(block):
            if char not in "{[":
                continue
            segment = _extract_balanced_json(block, index)
            if not segment:
                continue
            value = _loads_json_block(segment)
            if value is not _MISS:
                return value

    raise LLMError("LLM 未返回有效 JSON 格式。")
