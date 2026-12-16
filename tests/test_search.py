"""Tests for SearchProviderRegistry and SerperSearchProvider."""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

from tradescout.search import (
    SearchProvider,
    SearchProviderError,
    SearchRequest,
    SearchResult,
    SerperSearchProvider,
    create_default_registry,
    resolve_country_gl,
)
from tradescout.search.serper import sanitize_query


class DummyCustomProvider(SearchProvider):
    provider_id = "dummy"
    display_name = "Dummy Search"
    description = "Test extension provider"

    @classmethod
    def from_settings(cls, settings: dict) -> "DummyCustomProvider":
        return cls()

    def search(self, request: SearchRequest) -> list[SearchResult]:
        return [SearchResult(title="Dummy", url="https://dummy.example.org", provider=self.provider_id)]

    def test_connection(self) -> tuple[bool, str]:
        return True, "ok"


class TestSearchServices(unittest.TestCase):
    def test_country_gl_resolution(self) -> None:
        self.assertEqual(resolve_country_gl("Germany"), "de")
        self.assertEqual(resolve_country_gl("德国"), "de")
        self.assertEqual(resolve_country_gl("United States"), "us")
        self.assertEqual(resolve_country_gl("UAE"), "ae")
        self.assertEqual(resolve_country_gl("fr"), "fr")
        self.assertEqual(resolve_country_gl("UnknownLand"), "")

    def test_registry_extensibility(self) -> None:
        registry = create_default_registry()
        providers = registry.list_providers()
        self.assertEqual([p["id"] for p in providers], ["serper"])

        registry.register(DummyCustomProvider)
        providers_after = registry.list_providers()
        self.assertEqual([p["id"] for p in providers_after], ["serper", "dummy"])

        custom = registry.create("dummy", {})
        res = custom.search(SearchRequest(query="test"))
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0].domain, "dummy.example.org")

    def test_serper_missing_key_raises(self) -> None:
        provider = SerperSearchProvider(api_key="")
        with self.assertRaises(SearchProviderError):
            provider.search(SearchRequest(query="solar inverter germany"))

    @patch("tradescout.search.serper.requests.post")
    def test_serper_search_parses_organic_results(self, mock_post: MagicMock) -> None:
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "organic": [
                {
                    "title": "Nordic Solar GmbH - Wholesaler",
                    "link": "https://www.nordicsolar.de/contact",
                    "snippet": "Leading solar distributor in Hamburg. Email: info@nordicsolar.de",
                    "position": 1,
                }
            ]
        }
        mock_post.return_value = mock_resp

        provider = SerperSearchProvider(api_key="test-key")
        results = provider.search(SearchRequest(query="solar distributor", country="Germany", num_results=5))

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].domain, "nordicsolar.de")
        self.assertEqual(results[0].provider, "serper")

        _, kwargs = mock_post.call_args
        self.assertEqual(kwargs["headers"]["X-API-KEY"], "test-key")
        self.assertEqual(kwargs["json"]["gl"], "de")

    @patch("tradescout.search.serper.requests.post")
    def test_serper_unauthorized_error(self, mock_post: MagicMock) -> None:
        mock_resp = MagicMock()
        mock_resp.status_code = 403
        mock_resp.text = "Forbidden"
        mock_post.return_value = mock_resp

        provider = SerperSearchProvider(api_key="bad-key")
        ok, msg = provider.test_connection()
        self.assertFalse(ok)
        self.assertIn("无效", msg)

    def test_sanitize_query_strips_advanced_operators(self) -> None:
        self.assertEqual(
            sanitize_query("Poland vape shop distributor contact site:pl"),
            "Poland vape shop distributor contact",
        )
        self.assertEqual(
            sanitize_query("vape shop Poland -site:linkedin.com inurl:contact"),
            "vape shop Poland",
        )
        self.assertEqual(sanitize_query("plain B2B query"), "plain B2B query")

    @patch("tradescout.search.serper.requests.post")
    def test_serper_retries_without_advanced_operators(self, mock_post: MagicMock) -> None:
        rejected = MagicMock()
        rejected.status_code = 400
        rejected.text = '{"message":"Query pattern not allowed for free accounts.","statusCode":400}'

        accepted = MagicMock()
        accepted.status_code = 200
        accepted.json.return_value = {
            "organic": [
                {
                    "title": "Vape Polska - Dystrybutor",
                    "link": "https://www.vapepolska.pl/kontakt",
                    "snippet": "Hurtownia vapingowa. Email: kontakt@vapepolska.pl",
                    "position": 1,
                }
            ]
        }
        mock_post.side_effect = [rejected, accepted]

        provider = SerperSearchProvider(api_key="test-key")
        results = provider.search(
            SearchRequest(query="Poland vape shop distributor site:pl", country="Poland", num_results=10)
        )

        self.assertEqual(len(results), 1)
        self.assertEqual(mock_post.call_count, 2)
        retry_payload = mock_post.call_args_list[1].kwargs["json"]
        self.assertNotIn("site:", retry_payload["q"])
        self.assertEqual(retry_payload["q"], "Poland vape shop distributor")

    @patch("tradescout.search.serper.requests.post")
    def test_serper_query_pattern_error_message_is_actionable(self, mock_post: MagicMock) -> None:
        mock_resp = MagicMock()
        mock_resp.status_code = 400
        mock_resp.text = '{"message":"Query pattern not allowed for free accounts.","statusCode":400}'
        mock_post.return_value = mock_resp

        provider = SerperSearchProvider(api_key="test-key")
        with self.assertRaises(SearchProviderError) as ctx:
            provider.search(SearchRequest(query="vape shop Poland", country="Poland"))
        self.assertIn("免费账号", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
