"""Registry for pluggable search service providers."""

from __future__ import annotations

from typing import Any, Callable

from tradescout.search.base import SearchProvider, SearchProviderError
from tradescout.search.serper import SerperSearchProvider

ProviderFactory = Callable[[dict[str, Any]], SearchProvider]


class SearchProviderRegistry:
    """Central registry enabling future search engines to plug in cleanly."""

    def __init__(self) -> None:
        self._providers: dict[str, tuple[type[SearchProvider], ProviderFactory]] = {}

    def register(
        self,
        provider_cls: type[SearchProvider],
        factory: ProviderFactory | None = None,
    ) -> None:
        pid = provider_cls.provider_id
        if not pid:
            raise ValueError("SearchProvider must define a non-empty provider_id")
        if factory is None:
            factory = getattr(provider_cls, "from_settings", None)
            if factory is None:
                raise ValueError(f"Provider {pid} must implement from_settings or provide a factory")
        self._providers[pid] = (provider_cls, factory)

    def list_providers(self) -> list[dict[str, Any]]:
        return [cls.metadata() for cls, _ in self._providers.values()]

    def create(self, provider_id: str, settings: dict[str, Any]) -> SearchProvider:
        if provider_id not in self._providers:
            available = ", ".join(self._providers.keys())
            raise SearchProviderError(f"未知的搜索服务 '{provider_id}'，当前已注册: {available}")
        _, factory = self._providers[provider_id]
        return factory(settings)


def create_default_registry() -> SearchProviderRegistry:
    """Create the default registry with Serper registered."""
    registry = SearchProviderRegistry()
    registry.register(SerperSearchProvider)
    return registry
