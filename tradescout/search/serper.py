"""Serper (Google Search API) search provider implementation."""

from __future__ import annotations

import re
from typing import Any

import requests

from tradescout.search.base import (
    SearchProvider,
    SearchProviderError,
    SearchRequest,
    SearchResult,
    extract_domain,
)

# Common country names (English & Chinese) -> Google `gl` two-letter code
COUNTRY_GL_MAP: dict[str, str] = {
    "us": "us",
    "usa": "us",
    "united states": "us",
    "america": "us",
    "美国": "us",
    "uk": "gb",
    "gb": "gb",
    "united kingdom": "gb",
    "britain": "gb",
    "england": "gb",
    "英国": "gb",
    "de": "de",
    "germany": "de",
    "deutschland": "de",
    "德国": "de",
    "fr": "fr",
    "france": "fr",
    "法国": "fr",
    "it": "it",
    "italy": "it",
    "意大利": "it",
    "es": "es",
    "spain": "es",
    "西班牙": "es",
    "nl": "nl",
    "netherlands": "nl",
    "holland": "nl",
    "荷兰": "nl",
    "pl": "pl",
    "poland": "pl",
    "波兰": "pl",
    "ca": "ca",
    "canada": "ca",
    "加拿大": "ca",
    "au": "au",
    "australia": "au",
    "澳大利亚": "au",
    "jp": "jp",
    "japan": "jp",
    "日本": "jp",
    "kr": "kr",
    "south korea": "kr",
    "korea": "kr",
    "韩国": "kr",
    "sg": "sg",
    "singapore": "sg",
    "新加坡": "sg",
    "ae": "ae",
    "uae": "ae",
    "united arab emirates": "ae",
    "阿联酋": "ae",
    "迪拜": "ae",
    "sa": "sa",
    "saudi arabia": "sa",
    "沙特": "sa",
    "沙特阿拉伯": "sa",
    "br": "br",
    "brazil": "br",
    "巴西": "br",
    "mx": "mx",
    "mexico": "mx",
    "墨西哥": "mx",
    "in": "in",
    "india": "in",
    "印度": "in",
    "vn": "vn",
    "vietnam": "vn",
    "越南": "vn",
    "th": "th",
    "thailand": "th",
    "泰国": "th",
    "my": "my",
    "malaysia": "my",
    "马来西亚": "my",
    "id": "id",
    "indonesia": "id",
    "印尼": "id",
    "印度尼西亚": "id",
    "tr": "tr",
    "turkey": "tr",
    "turkiye": "tr",
    "土耳其": "tr",
    "za": "za",
    "south africa": "za",
    "南非": "za",
    "ru": "ru",
    "russia": "ru",
    "俄罗斯": "ru",
}


def resolve_country_gl(country: str) -> str:
    """Resolve country string to Google Search `gl` country code when known."""
    normalized = (country or "").strip().lower()
    if not normalized:
        return ""
    if normalized in COUNTRY_GL_MAP:
        return COUNTRY_GL_MAP[normalized]
    if len(normalized) == 2 and normalized.isalpha():
        return normalized
    return ""


# Advanced Google operators (site:, inurl:, filetype: ...) that Serper's free plan
# rejects with HTTP 400 "Query pattern not allowed for free accounts".
_ADVANCED_OPERATOR_PATTERN = re.compile(
    r"-?\b(?:site|inurl|allinurl|intitle|allintitle|filetype|ext|cache|related|source|before|after|daterange)"
    r"\s*:\s*(?:\"[^\"]*\"|\S+)",
    re.IGNORECASE,
)


def sanitize_query(query: str) -> str:
    """Strip advanced Google search operators so free Serper accounts can run the query."""
    cleaned = _ADVANCED_OPERATOR_PATTERN.sub(" ", query or "")
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    cleaned = re.sub(r"^(?:[-+]\s*)+", "", cleaned).strip()
    return cleaned


def _is_query_pattern_error(resp: requests.Response) -> bool:
    """Detect Serper's free-plan rejection of advanced query operators."""
    if resp.status_code != 400:
        return False
    try:
        return "query pattern" in (resp.text or "").lower()
    except Exception:
        return False


class SerperSearchProvider(SearchProvider):
    """Google Search backed by Serper.dev REST API."""

    provider_id = "serper"
    display_name = "Serper (Google Search API)"
    description = "通过 Serper.dev 获取实时 Google 搜索结果，适合高准确率 B2B 企业与官网发现。"

    def __init__(
        self,
        api_key: str,
        endpoint: str = "https://google.serper.dev/search",
        default_hl: str = "en",
        timeout: int = 15,
    ) -> None:
        self.api_key = (api_key or "").strip()
        self.endpoint = (endpoint or "https://google.serper.dev/search").strip()
        self.default_hl = (default_hl or "en").strip()
        self.timeout = timeout

    @classmethod
    def config_fields(cls) -> list[dict[str, Any]]:
        return [
            {
                "key": "serper_api_key",
                "label": "Serper API Key",
                "type": "secret",
                "required": True,
                "placeholder": "从 serper.dev 获取的 API Key",
            },
            {
                "key": "serper_endpoint",
                "label": "Serper API Endpoint",
                "type": "text",
                "required": False,
                "default": "https://google.serper.dev/search",
            },
            {
                "key": "serper_default_hl",
                "label": "默认搜索语言 (hl)",
                "type": "text",
                "required": False,
                "default": "en",
            },
        ]

    @classmethod
    def from_settings(cls, settings: dict[str, Any]) -> "SerperSearchProvider":
        return cls(
            api_key=str(settings.get("serper_api_key") or ""),
            endpoint=str(settings.get("serper_endpoint") or "https://google.serper.dev/search"),
            default_hl=str(settings.get("serper_default_hl") or "en"),
        )

    def search(self, request: SearchRequest) -> list[SearchResult]:
        if not self.api_key:
            raise SearchProviderError("未配置 Serper API Key，请前往「系统设置」页面填写并保存。")

        payload: dict[str, Any] = {
            "q": request.query,
            "num": max(1, min(int(request.num_results), 100)),
            "page": max(1, int(request.page)),
            "hl": request.language or self.default_hl or "en",
        }
        gl = resolve_country_gl(request.country)
        if gl:
            payload["gl"] = gl

        headers = {
            "X-API-KEY": self.api_key,
            "Content-Type": "application/json",
        }

        def post(payload_body: dict[str, Any]) -> requests.Response:
            try:
                return requests.post(
                    self.endpoint,
                    headers=headers,
                    json=payload_body,
                    timeout=self.timeout,
                )
            except requests.RequestException as exc:
                raise SearchProviderError(f"Serper 网络请求失败: {exc}") from exc

        resp = post(payload)
        if _is_query_pattern_error(resp):
            # Free Serper accounts reject advanced operators; retry once without them.
            sanitized = sanitize_query(payload["q"])
            if sanitized and sanitized != payload["q"].strip():
                payload["q"] = sanitized
                resp = post(payload)

        if resp.status_code in (401, 403):
            raise SearchProviderError("Serper API Key 无效或无权限，请检查「系统设置」中的密钥。")
        if resp.status_code == 429:
            raise SearchProviderError("Serper API 请求频率或额度超限 (HTTP 429)，请稍后重试或检查配额。")
        if resp.status_code >= 400:
            detail = resp.text[:200]
            if _is_query_pattern_error(resp):
                raise SearchProviderError(
                    "Serper 免费账号不允许使用高级搜索语法（如 site:、inurl:、filetype:），"
                    f"当前查询移除这些语法后仍被拒绝，请更换行业词/关键词，或升级 Serper 套餐。原始响应: {detail}"
                )
            raise SearchProviderError(f"Serper API 返回错误 (HTTP {resp.status_code}): {detail}")

        try:
            data = resp.json()
        except ValueError as exc:
            raise SearchProviderError("Serper 返回了无法解析的 JSON 响应。") from exc

        results: list[SearchResult] = []
        organic = data.get("organic") or []
        for idx, item in enumerate(organic, start=1):
            link = str(item.get("link") or "").strip()
            if not link:
                continue
            results.append(
                SearchResult(
                    title=str(item.get("title") or "").strip(),
                    url=link,
                    domain=extract_domain(link),
                    snippet=str(item.get("snippet") or "").strip(),
                    position=int(item.get("position") or idx),
                    provider=self.provider_id,
                    raw_metadata={
                        "sitelinks": item.get("sitelinks", []),
                        "date": item.get("date", ""),
                    },
                )
            )
        return results

    def test_connection(self) -> tuple[bool, str]:
        try:
            results = self.search(SearchRequest(query="B2B industrial supplier", num_results=2))
            return True, f"Serper 连接成功，测试检索返回 {len(results)} 条结果。"
        except SearchProviderError as exc:
            return False, str(exc)
