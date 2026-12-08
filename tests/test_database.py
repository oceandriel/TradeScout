"""Tests for SQLite database persistence, secret masking, and lead deduplication."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from tradescout.database import Database


class TestDatabase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.tmp.name) / "test.db")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_settings_secret_masking_and_preservation(self) -> None:
        initial = self.db.get_settings(mask_secrets=True)
        self.assertFalse(initial["has_serper_api_key"])
        self.assertEqual(initial["serper_api_key"], "")

        # Save real keys
        saved = self.db.update_settings(
            {
                "serper_api_key": "serper_live_1234567890abcd",
                "llm_api_key": "sk-test-999988887777",
                "llm_model": "deepseek-chat",
            }
        )
        self.assertTrue(saved["has_serper_api_key"])
        self.assertNotIn("1234567890", saved["serper_api_key"])
        self.assertTrue(saved["serper_api_key"].endswith("abcd"))

        # Updating another setting with masked placeholder must NOT overwrite raw key
        self.db.update_settings(
            {
                "serper_api_key": saved["serper_api_key"],
                "llm_model": "gpt-4o-mini",
            }
        )
        raw = self.db.get_settings(mask_secrets=False)
        self.assertEqual(raw["serper_api_key"], "serper_live_1234567890abcd")
        self.assertEqual(raw["llm_api_key"], "sk-test-999988887777")
        self.assertEqual(raw["llm_model"], "gpt-4o-mini")

        # Explicit clear removes secret
        cleared = self.db.update_settings({"clear_serper_api_key": True})
        self.assertFalse(cleared["has_serper_api_key"])
        self.assertEqual(self.db.get_settings(mask_secrets=False)["serper_api_key"], "")

    def test_leads_upsert_deduplication_and_filtering(self) -> None:
        task = self.db.create_task(industry="LED Lighting", country="Germany")

        lead1, created1 = self.db.upsert_lead(
            {
                "task_id": task["id"],
                "company_name": "acme-lighting.de",
                "website": "https://acme-lighting.de",
                "domain": "acme-lighting.de",
                "country": "Germany",
                "industry": "LED Lighting",
                "email": "",
                "source_url": "https://acme-lighting.de",
                "source_provider": "Serper",
            }
        )
        self.assertTrue(created1)

        # Upsert same domain with better company name & email merges cleanly
        lead2, created2 = self.db.upsert_lead(
            {
                "task_id": task["id"],
                "company_name": "Acme Lighting GmbH",
                "website": "https://acme-lighting.de",
                "domain": "acme-lighting.de",
                "country": "Germany",
                "industry": "LED Lighting",
                "email": "sales@acme-lighting.de",
                "contact_person": "Hans Weber",
                "source_url": "https://acme-lighting.de/contact",
                "source_provider": "Serper",
            }
        )
        self.assertFalse(created2)
        self.assertEqual(lead2["id"], lead1["id"])
        self.assertEqual(lead2["company_name"], "Acme Lighting GmbH")
        self.assertEqual(lead2["email"], "sales@acme-lighting.de")
        self.assertEqual(lead2["contact_person"], "Hans Weber")

        listed = self.db.list_leads(country="Germany", has_email=True)
        self.assertEqual(listed["total"], 1)

        updated = self.db.update_lead(lead1["id"], {"status": "starred"})
        self.assertIsNotNone(updated)
        self.assertEqual(updated["status"], "starred")
        self.assertEqual(self.db.get_stats()["starred"], 1)

        self.assertTrue(self.db.delete_lead(lead1["id"]))
        self.assertEqual(self.db.list_leads()["total"], 0)


if __name__ == "__main__":
    unittest.main()
