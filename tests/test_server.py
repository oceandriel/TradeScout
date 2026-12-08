"""End-to-end HTTP server & REST API integration tests."""

from __future__ import annotations

import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib import error, request

from tradescout.server import create_server


class TestHTTPServer(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.server = create_server(host="127.0.0.1", port=0, data_dir=Path(self.tmp.name))
        self.port = self.server.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)
        self.tmp.cleanup()

    def _req(self, path: str, method: str = "GET", body: dict | None = None) -> tuple[int, bytes]:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Content-Type": "application/json"} if body is not None else {}
        req = request.Request(f"{self.base_url}{path}", data=data, headers=headers, method=method)
        try:
            with request.urlopen(req, timeout=5) as resp:
                return resp.status, resp.read()
        except error.HTTPError as exc:
            try:
                return exc.code, exc.read()
            finally:
                exc.close()

    def test_ui_and_health(self) -> None:
        status, html = self._req("/")
        self.assertEqual(status, 200)
        html_text = html.decode("utf-8")
        self.assertIn("TradeScout", html_text)
        self.assertIn("composeModal", html_text)
        self.assertIn("composeMailtoAnchor", html_text)

        st_css, body_css = self._req("/static/styles.css")
        self.assertEqual(st_css, 200)
        self.assertGreater(len(body_css), 100)

        st_js, body_js = self._req("/static/app.js")
        self.assertEqual(st_js, 200)
        js_text = body_js.decode("utf-8")
        self.assertIn("buildMailtoUri", js_text)
        self.assertIn("buildEmailDraft", js_text)

        status, body = self._req("/api/health")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["status"], "ok")

    def test_settings_put_get_and_task_rejection_without_key(self) -> None:
        # Starting task before configuring Serper key should return 400
        status, err_body = self._req(
            "/api/tasks",
            method="POST",
            body={"industry": "LED Lighting", "country": "Germany"},
        )
        self.assertEqual(status, 400)
        self.assertIn("Serper API Key", json.loads(err_body)["error"])

        # Save settings via UI API
        status, put_body = self._req(
            "/api/settings",
            method="PUT",
            body={"serper_api_key": "serper_secret_987654", "llm_enabled": False},
        )
        self.assertEqual(status, 200)
        payload = json.loads(put_body)
        self.assertTrue(payload["settings"]["has_serper_api_key"])
        self.assertNotIn("987654", payload["settings"]["serper_api_key"])

    @patch("tradescout.agent.crawler.requests.get")
    @patch("tradescout.search.serper.requests.post")
    def test_full_task_and_csv_export_flow(self, mock_post: MagicMock, mock_get: MagicMock) -> None:
        self._req(
            "/api/settings",
            method="PUT",
            body={"serper_api_key": "serper_live_abc", "llm_enabled": False},
        )

        serper_resp = MagicMock()
        serper_resp.status_code = 200
        serper_resp.json.return_value = {
            "organic": [
                {
                    "title": "Alpen Pumps AG",
                    "link": "https://alpenpumps.de",
                    "snippet": "Industrial pump supplier Germany.",
                    "position": 1,
                }
            ]
        }
        mock_post.return_value = serper_resp

        site_resp = MagicMock()
        site_resp.status_code = 200
        site_resp.url = "https://alpenpumps.de"
        site_resp.headers = {"Content-Type": "text/html"}
        site_resp.encoding = "utf-8"
        site_resp.text = "<html><title>Alpen Pumps AG</title><body>info@alpenpumps.de</body></html>"
        mock_get.return_value = site_resp

        status, create_body = self._req(
            "/api/tasks",
            method="POST",
            body={"industry": "Industrial Pumps", "country": "Germany", "max_queries": 1},
        )
        self.assertEqual(status, 201)
        task_id = json.loads(create_body)["task"]["id"]

        # Poll until background thread finishes
        task_status = ""
        for _ in range(30):
            _, detail_raw = self._req(f"/api/tasks/{task_id}")
            detail = json.loads(detail_raw)
            task_status = detail["task"]["status"]
            if task_status in ("completed", "failed"):
                break
            time.sleep(0.05)

        self.assertEqual(task_status, "completed")

        status, csv_bytes = self._req("/api/leads/export?format=csv")
        self.assertEqual(status, 200)
        csv_text = csv_bytes.decode("utf-8-sig")
        self.assertIn("Alpen Pumps AG", csv_text)
        self.assertIn("info@alpenpumps.de", csv_text)


if __name__ == "__main__":
    unittest.main()
