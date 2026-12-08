"""Tests for website email crawler and TradeScoutAgent end-to-end execution."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from tradescout.agent import TradeScoutAgent, extract_emails, fetch_company_page
from tradescout.database import Database
from tradescout.search import create_default_registry


class TestCrawlerAndAgent(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.tmp.name) / "agent_test.db")
        self.registry = create_default_registry()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_extract_emails_filters_noise_and_prioritizes_domain(self) -> None:
        sample = (
            "Asset logo@2x.png, placeholder test@example.com, "
            "support@gmail.com, sales@solar-gmbh.de, info@solar-gmbh.de"
        )
        emails = extract_emails(sample, preferred_domain="solar-gmbh.de")
        self.assertNotIn("test@example.com", emails)
        self.assertNotIn("logo@2x.png", emails)
        self.assertEqual(emails[0], "sales@solar-gmbh.de")

    @patch("tradescout.agent.crawler.requests.get")
    def test_fetch_company_page_follows_contact_link(self, mock_get: MagicMock) -> None:
        home_resp = MagicMock()
        home_resp.status_code = 200
        home_resp.url = "https://euroled.de/"
        home_resp.headers = {"Content-Type": "text/html; charset=utf-8"}
        home_resp.encoding = "utf-8"
        home_resp.text = (
            "<html><head><title>EuroLED GmbH | Industrial Lighting</title></head>"
            '<body><a href="/contact">Contact Us</a><p>LED wholesale in Munich</p></body></html>'
        )

        contact_resp = MagicMock()
        contact_resp.status_code = 200
        contact_resp.url = "https://euroled.de/contact"
        contact_resp.headers = {"Content-Type": "text/html; charset=utf-8"}
        contact_resp.encoding = "utf-8"
        contact_resp.text = (
            "<html><body><h1>Contact</h1>"
            '<a href="mailto:export@euroled.de">Email Export</a></body></html>'
        )

        mock_get.side_effect = [home_resp, contact_resp]
        page = fetch_company_page("https://euroled.de/")

        self.assertTrue(page.fetch_ok)
        self.assertEqual(page.domain, "euroled.de")
        self.assertIn("export@euroled.de", page.emails)
        self.assertEqual(page.contact_url, "https://euroled.de/contact")

    @patch("tradescout.agent.crawler.requests.get")
    @patch("tradescout.search.serper.requests.post")
    def test_agent_rule_based_pipeline(self, mock_post: MagicMock, mock_get: MagicMock) -> None:
        self.db.update_settings(
            {
                "serper_api_key": "serper-test-key",
                "llm_enabled": False,
                "max_queries_per_task": 1,
                "crawl_websites": True,
            }
        )

        serper_resp = MagicMock()
        serper_resp.status_code = 200
        serper_resp.json.return_value = {
            "organic": [
                {
                    "title": "Bavaria Medical Supply GmbH - Home",
                    "link": "https://bavariamed.de",
                    "snippet": "Medical consumables importer in Germany.",
                    "position": 1,
                }
            ]
        }
        mock_post.return_value = serper_resp

        site_resp = MagicMock()
        site_resp.status_code = 200
        site_resp.url = "https://bavariamed.de"
        site_resp.headers = {"Content-Type": "text/html"}
        site_resp.encoding = "utf-8"
        site_resp.text = (
            "<html><head><title>Bavaria Medical Supply GmbH</title></head>"
            "<body>Contact: procurement@bavariamed.de</body></html>"
        )
        mock_get.return_value = site_resp

        agent = TradeScoutAgent(self.db, self.registry)
        task = self.db.create_task(industry="Medical Gloves", country="Germany")
        done = agent.run_task(task_id=task["id"], max_queries=1, crawl_websites=True)

        self.assertEqual(done["status"], "completed")
        self.assertEqual(done["leads_count"], 1)
        leads = self.db.list_leads(task_id=task["id"])["items"]
        self.assertEqual(len(leads), 1)
        self.assertEqual(leads[0]["email"], "procurement@bavariamed.de")
        self.assertEqual(leads[0]["company_name"], "Bavaria Medical Supply GmbH")

    @patch("tradescout.agent.crawler.requests.get")
    @patch("requests.post")
    def test_agent_llm_assisted_pipeline(
        self,
        mock_post: MagicMock,
        mock_get: MagicMock,
    ) -> None:
        self.db.update_settings(
            {
                "serper_api_key": "serper-test-key",
                "llm_enabled": True,
                "llm_api_key": "sk-test-key",
                "llm_model": "gpt-4o-mini",
            }
        )

        # Mock crawled site
        site_resp = MagicMock()
        site_resp.status_code = 200
        site_resp.url = "https://rheinsolar.de"
        site_resp.headers = {"Content-Type": "text/html"}
        site_resp.encoding = "utf-8"
        site_resp.text = (
            "<html><head><title>Rhein Solar Distribution GmbH</title></head>"
            "<body>Managing Director: Lukas Meyer. Email: lukas@rheinsolar.de</body></html>"
        )
        mock_get.return_value = site_resp

        llm_calls = {"count": 0}

        def post_router(url: str, **kwargs):
            resp = MagicMock()
            resp.status_code = 200
            if "serper.dev" in url:
                resp.json.return_value = {
                    "organic": [
                        {
                            "title": "Rhein Solar Distribution",
                            "link": "https://rheinsolar.de",
                            "snippet": "Solar inverter wholesale partner in Cologne.",
                            "position": 1,
                        }
                    ]
                }
                return resp

            llm_calls["count"] += 1
            if llm_calls["count"] == 1:
                resp.json.return_value = {
                    "choices": [{"message": {"content": '{"queries": ["solar inverter distributor Germany"]}'}}]
                }
            else:
                resp.json.return_value = {
                    "choices": [
                        {
                            "message": {
                                "content": (
                                    '{"leads": [{"company_name": "Rhein Solar Distribution GmbH", '
                                    '"website": "https://rheinsolar.de", "domain": "rheinsolar.de", '
                                    '"country": "Germany", "industry": "Solar Inverter", '
                                    '"contact_person": "Lukas Meyer (Managing Director)", '
                                    '"email": "lukas@rheinsolar.de", "source_url": "https://rheinsolar.de", '
                                    '"notes": "德国光伏逆变器批发商"}]}'
                                )
                            }
                        }
                    ]
                }
            return resp

        mock_post.side_effect = post_router

        agent = TradeScoutAgent(self.db, self.registry)
        task = self.db.create_task(industry="Solar Inverter", country="Germany")
        done = agent.run_task(task_id=task["id"], max_queries=1, crawl_websites=True)

        self.assertEqual(done["status"], "completed")
        self.assertEqual(done["leads_count"], 1)
        leads = self.db.list_leads(task_id=task["id"])["items"]
        self.assertEqual(leads[0]["contact_person"], "Lukas Meyer (Managing Director)")
        self.assertEqual(leads[0]["email"], "lukas@rheinsolar.de")
        self.assertEqual(leads[0]["notes"], "德国光伏逆变器批发商")


if __name__ == "__main__":
    unittest.main()
