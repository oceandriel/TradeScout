"""Abstract search service interfaces and shared data models."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse


class SearchProviderError(RuntimeError):
    """Raised when a search provider fails or is misconfigured."""


@dataclass(frozen=True)
class SearchRequest:
    """Normalized search request passed to any SearchProvider."""

    query: str
    country: str = ""
    language: str = "en"
    num_results: int = 10
    page: int = 1


@dataclass
class SearchResult:
    """Normalized search result item returned by any SearchProvider."""

    title: str
    url: str
    snippet: str = ""
    position: int = 0
    provider: str = ""
    domain: str = ""
    raw_metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.domain and self.url:
            self.domain = extract_domain(self.url)


def extract_domain(url: str) -> str:
    """Extract normalized root/host domain without leading www."""
    try:
        parsed = urlparse(url if "://" in url else f"https://{url}")
        host = (parsed.netloc or parsed.path.split("/")[0]).lower().strip()
        if ":" in host:
            host = host.split(":", 1)[0]
        if host.startswith("www."):
            host = host[4:]
        return host
    except Exception:
        return ""


class SearchProvider(ABC):
    """Base contract for extensible search engine backends."""

    provider_id: str = ""
    display_name: str = ""
    description: str = ""

    @classmethod
    def metadata(cls) -> dict[str, Any]:
        """Describe provider metadata for UI and API discovery."""
        return {
            "id": cls.provider_id,
            "name": cls.display_name,
            "description": cls.description,
            "fields": cls.config_fields(),
        }

    @classmethod
    def config_fields(cls) -> list[dict[str, Any]]:
        """Declare UI configuration fields required by this provider."""
        return []

    @abstractmethod
    def search(self, request: SearchRequest) -> list[SearchResult]:
        """Execute a search query and return normalized results."""

    @abstractmethod
    def test_connection(self) -> tuple[bool, str]:
        """Verify credentials and connectivity."""
