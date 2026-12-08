"""Extensible search service package."""

from tradescout.search.base import (
    SearchProvider,
    SearchProviderError,
    SearchRequest,
    SearchResult,
    extract_domain,
)
from tradescout.search.registry import SearchProviderRegistry, create_default_registry
from tradescout.search.serper import SerperSearchProvider, resolve_country_gl

__all__ = [
    "SearchProvider",
    "SearchProviderError",
    "SearchProviderRegistry",
    "SearchRequest",
    "SearchResult",
    "SerperSearchProvider",
    "create_default_registry",
    "extract_domain",
    "resolve_country_gl",
]
