"""Lightweight stdlib HTTP server providing TradeScout REST API and Web UI."""

from __future__ import annotations

import argparse
import csv
import io
import json
import logging
import mimetypes
import signal
import sys
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from tradescout import __version__
from tradescout.agent import TradeScoutAgent
from tradescout.config import (
    LLM_PRESETS,
    RuntimeConfig,
    is_masked_placeholder,
    resolve_runtime_config,
)
from tradescout.database import Database
from tradescout.llm import LLMClient
from tradescout.search import SearchProviderError, SearchProviderRegistry, create_default_registry

WEB_DIR = Path(__file__).resolve().parent / "web"
logger = logging.getLogger(__name__)


class AppContainer:
    """Shared application state injected into the HTTP server."""

    def __init__(
        self,
        config: RuntimeConfig,
        db: Database | None = None,
        registry: SearchProviderRegistry | None = None,
    ) -> None:
        self.config = config
        self.db = db or Database(config.db_path)
        self.registry = registry or create_default_registry()
        self.agent = TradeScoutAgent(self.db, self.registry)


class TradeScoutHTTPServer(ThreadingHTTPServer):
    """Multi-threaded stdlib HTTP server with fast socket reuse."""

    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, server_address: tuple[str, int], app: AppContainer) -> None:
        self.app = app
        super().__init__(server_address, TradeScoutHandler)


class TradeScoutHandler(BaseHTTPRequestHandler):
    """Request handler routing Web UI assets and JSON REST API."""

    server: TradeScoutHTTPServer

    def log_message(self, format: str, *args: Any) -> None:
        logger.info("%s - %s", self.address_string(), format % args)

    @property
    def app(self) -> AppContainer:
        return self.server.app

    # ------------------------------------------------------------------
    # Response helpers
    # ------------------------------------------------------------------

    def _send_json(self, status: int, payload: Any) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_bytes(
        self,
        status: int,
        data: bytes,
        content_type: str,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def _read_json_body(self) -> dict[str, Any]:
        raw_len = self.headers.get("Content-Length")
        if not raw_len:
            return {}
        try:
            length = int(raw_len)
        except ValueError as exc:
            raise ValueError("Invalid Content-Length") from exc
        if length <= 0:
            return {}
        if length > 2_000_000:
            raise ValueError("Request body too large")
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("请求体必须是有效 JSON") from exc
        if not isinstance(data, dict):
            raise ValueError("JSON body must be an object")
        return data

    # ------------------------------------------------------------------
    # HTTP method dispatch
    # ------------------------------------------------------------------

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        query = parse_qs(parsed.query)

        if path == "/" or path == "/index.html":
            self._serve_static_file("index.html")
            return
        if path.startswith("/static/"):
            rel = path[len("/static/") :]
            self._serve_static_file(rel)
            return

        if path == "/api/health":
            self._send_json(HTTPStatus.OK, {"status": "ok", "version": __version__})
            return

        if path == "/api/stats":
            self._send_json(HTTPStatus.OK, self.app.db.get_stats())
            return

        if path == "/api/settings":
            self._send_json(
                HTTPStatus.OK,
                {
                    "settings": self.app.db.get_settings(mask_secrets=True),
                    "search_providers": self.app.registry.list_providers(),
                    "llm_presets": LLM_PRESETS,
                },
            )
            return

        if path == "/api/tasks":
            limit = self._qs_int(query, "limit", 20, 1, 100)
            self._send_json(HTTPStatus.OK, {"items": self.app.db.list_tasks(limit=limit)})
            return

        if path.startswith("/api/tasks/"):
            task_id = path[len("/api/tasks/") :].strip("/")
            task = self.app.db.get_task(task_id)
            if not task:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "未找到该搜索任务"})
                return
            leads_data = self.app.db.list_leads(task_id=task_id, limit=200)
            self._send_json(HTTPStatus.OK, {"task": task, "leads": leads_data["items"]})
            return

        if path == "/api/leads/export":
            self._handle_export_leads(query)
            return

        if path == "/api/leads":
            data = self.app.db.list_leads(
                q=self._qs_str(query, "q"),
                country=self._qs_str(query, "country"),
                industry=self._qs_str(query, "industry"),
                status=self._qs_str(query, "status"),
                task_id=self._qs_str(query, "task_id"),
                has_email=self._qs_str(query, "has_email").lower() in ("1", "true", "yes"),
                trash=self._qs_str(query, "trash").lower() in ("1", "true", "yes"),
                limit=self._qs_int(query, "limit", 200, 1, 1000),
                offset=self._qs_int(query, "offset", 0, 0, 100000),
            )
            self._send_json(HTTPStatus.OK, data)
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown endpoint: {path}"})

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = unquote(parsed.path)

        try:
            body = self._read_json_body()
        except ValueError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return

        if path == "/api/leads/trash/empty":
            purged = self.app.db.purge_trashed_leads()
            self._send_json(HTTPStatus.OK, {"message": f"已彻底删除 {purged} 条客户记录", "purged": purged})
            return

        if path.startswith("/api/leads/") and path.endswith("/restore"):
            lead_id = self._parse_lead_id(path[len("/api/leads/") : -len("/restore")])
            if lead_id is None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "无效的客户 ID"})
                return
            lead = self.app.db.restore_lead(lead_id)
            if not lead:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "回收站中未找到该客户记录"})
                return
            self._send_json(HTTPStatus.OK, {"message": "客户已恢复", "lead": lead})
            return

        if path == "/api/tasks":
            industry = str(body.get("industry") or "").strip()
            country = str(body.get("country") or "").strip()
            keywords = str(body.get("keywords") or "").strip()
            if not industry or not country:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "请同时输入目标行业和目标国家。"})
                return

            settings = self.app.db.get_settings(mask_secrets=False)
            provider_id = str(settings.get("search_provider") or "serper")
            try:
                # Fail fast if search provider isn't configured (e.g., missing Serper API key)
                if provider_id == "serper" and not str(settings.get("serper_api_key") or "").strip():
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"error": "尚未配置 Serper API Key，请先到「系统设置」填写并保存。"},
                    )
                    return
                self.app.registry.create(provider_id, settings)
            except SearchProviderError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            max_queries = body.get("max_queries")
            crawl_websites = body.get("crawl_websites")
            task = self.app.agent.start_task_async(
                industry=industry,
                country=country,
                keywords=keywords,
                max_queries=int(max_queries) if max_queries is not None else None,
                crawl_websites=bool(crawl_websites) if crawl_websites is not None else None,
            )
            self._send_json(HTTPStatus.CREATED, {"task": task})
            return

        if path == "/api/settings/test-search":
            merged = self._merge_with_saved_settings(body)
            provider_id = str(merged.get("search_provider") or "serper")
            try:
                provider = self.app.registry.create(provider_id, merged)
                ok, msg = provider.test_connection()
                status = HTTPStatus.OK if ok else HTTPStatus.BAD_REQUEST
                self._send_json(status, {"ok": ok, "message": msg})
            except SearchProviderError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "message": str(exc)})
            return

        if path == "/api/settings/test-llm":
            merged = self._merge_with_saved_settings(body)
            client = LLMClient.from_settings(merged)
            ok, msg = client.test_connection()
            status = HTTPStatus.OK if ok else HTTPStatus.BAD_REQUEST
            self._send_json(status, {"ok": ok, "message": msg})
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown endpoint: {path}"})

    def do_PUT(self) -> None:
        parsed = urlparse(self.path)
        path = unquote(parsed.path)

        try:
            body = self._read_json_body()
        except ValueError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return

        if path == "/api/settings":
            updated = self.app.db.update_settings(body)
            self._send_json(
                HTTPStatus.OK,
                {
                    "message": "设置已保存",
                    "settings": updated,
                },
            )
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown endpoint: {path}"})

    def do_PATCH(self) -> None:
        parsed = urlparse(self.path)
        path = unquote(parsed.path)

        try:
            body = self._read_json_body()
        except ValueError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return

        if path.startswith("/api/leads/"):
            lead_id = self._parse_lead_id(path[len("/api/leads/") :])
            if lead_id is None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "无效的客户 ID"})
                return
            lead = self.app.db.update_lead(lead_id, body)
            if not lead:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "未找到该客户记录"})
                return
            self._send_json(HTTPStatus.OK, {"lead": lead})
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown endpoint: {path}"})

    def do_DELETE(self) -> None:
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        query = parse_qs(parsed.query)

        if path.startswith("/api/tasks/"):
            task_id = path[len("/api/tasks/") :].strip("/")
            if not task_id:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "无效的任务 ID"})
                return
            deleted = self.app.db.delete_task(task_id)
            if not deleted:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "未找到该搜索任务"})
                return
            self._send_json(HTTPStatus.OK, {"deleted": True, "id": task_id})
            return

        if path.startswith("/api/leads/"):
            lead_id = self._parse_lead_id(path[len("/api/leads/") :])
            if lead_id is None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "无效的客户 ID"})
                return
            purge = self._qs_str(query, "purge").lower() in ("1", "true", "yes")
            deleted = self.app.db.delete_lead(lead_id, purge=purge)
            if not deleted:
                message = "回收站中未找到该客户记录" if purge else "未找到该客户记录（可能已移入回收站）"
                self._send_json(HTTPStatus.NOT_FOUND, {"error": message})
                return
            self._send_json(HTTPStatus.OK, {"deleted": True, "purged": purge, "id": lead_id})
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown endpoint: {path}"})

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _merge_with_saved_settings(self, incoming: dict[str, Any]) -> dict[str, Any]:
        saved = self.app.db.get_settings(mask_secrets=False)
        merged = dict(saved)
        for key, val in incoming.items():
            if key not in merged:
                continue
            if key in ("serper_api_key", "llm_api_key"):
                s = str(val or "").strip()
                if s and not is_masked_placeholder(s):
                    merged[key] = s
            else:
                merged[key] = val
        return merged

    def _serve_static_file(self, relative_path: str) -> None:
        clean = relative_path.lstrip("/\\")
        target = (WEB_DIR / clean).resolve()
        if not str(target).startswith(str(WEB_DIR.resolve())) or not target.is_file():
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Static file not found"})
            return

        mime, _ = mimetypes.guess_type(str(target))
        content_type = f"{mime or 'application/octet-stream'}"
        if content_type.startswith("text/") or content_type == "application/javascript":
            content_type += "; charset=utf-8"

        self._send_bytes(HTTPStatus.OK, target.read_bytes(), content_type)

    def _handle_export_leads(self, query: dict[str, list[str]]) -> None:
        fmt = self._qs_str(query, "format", "csv").lower()
        data = self.app.db.list_leads(
            q=self._qs_str(query, "q"),
            country=self._qs_str(query, "country"),
            industry=self._qs_str(query, "industry"),
            status=self._qs_str(query, "status"),
            task_id=self._qs_str(query, "task_id"),
            has_email=self._qs_str(query, "has_email").lower() in ("1", "true", "yes"),
            limit=5000,
        )
        items = data["items"]

        if fmt == "json":
            payload = json.dumps(items, ensure_ascii=False, indent=2).encode("utf-8")
            self._send_bytes(
                HTTPStatus.OK,
                payload,
                "application/json; charset=utf-8",
                {"Content-Disposition": 'attachment; filename="tradescout-leads.json"'},
            )
            return

        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(
            [
                "ID",
                "公司名称",
                "官网",
                "国家",
                "行业",
                "联系人",
                "邮箱",
                "信息来源URL",
                "搜索引擎",
                "备注",
                "状态",
                "创建时间",
            ]
        )
        for item in items:
            writer.writerow(
                [
                    item["id"],
                    item["company_name"],
                    item["website"],
                    item["country"],
                    item["industry"],
                    item["contact_person"],
                    item["email"],
                    item["source_url"],
                    item["source_provider"],
                    item["notes"],
                    item["status"],
                    item["created_at"],
                ]
            )
        # UTF-8 BOM ensures Excel on Windows displays Chinese cleanly
        csv_bytes = ("\ufeff" + output.getvalue()).encode("utf-8")
        self._send_bytes(
            HTTPStatus.OK,
            csv_bytes,
            "text/csv; charset=utf-8",
            {"Content-Disposition": 'attachment; filename="tradescout-leads.csv"'},
        )

    @staticmethod
    def _parse_lead_id(raw: str) -> int | None:
        try:
            return int(raw.strip("/"))
        except ValueError:
            return None

    @staticmethod
    def _qs_str(query: dict[str, list[str]], key: str, default: str = "") -> str:
        vals = query.get(key)
        return vals[0] if vals else default

    @staticmethod
    def _qs_int(
        query: dict[str, list[str]],
        key: str,
        default: int,
        min_val: int,
        max_val: int,
    ) -> int:
        vals = query.get(key)
        if not vals:
            return default
        try:
            return max(min_val, min(int(vals[0]), max_val))
        except ValueError:
            return default


def create_server(
    host: str | None = None,
    port: int | None = None,
    data_dir: str | Path | None = None,
) -> TradeScoutHTTPServer:
    """Instantiate configured AppContainer and TradeScoutHTTPServer."""
    cfg = resolve_runtime_config(host=host, port=port, data_dir=data_dir)
    app = AppContainer(cfg)
    return TradeScoutHTTPServer((cfg.host, cfg.port), app)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="TradeScout B2B Customer Search Agent")
    parser.add_argument("--host", default=None, help="Bind host (default: 127.0.0.1 or TRADESCOUT_HOST)")
    parser.add_argument("--port", type=int, default=None, help="Bind port (default: 8080 or TRADESCOUT_PORT)")
    parser.add_argument(
        "--data-dir",
        default=None,
        help="Persistent data directory (default: ./data or TRADESCOUT_DATA_DIR)",
    )
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    server = create_server(host=args.host, port=args.port, data_dir=args.data_dir)
    actual_host, actual_port = server.server_address[:2]

    def _shutdown_handler(signum: int, _frame: Any) -> None:
        logger.info("Received signal %s, shutting down TradeScout...", signum)
        server.shutdown()

    signal.signal(signal.SIGINT, _shutdown_handler)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _shutdown_handler)

    print(
        f"TradeScout v{__version__} running at http://{actual_host}:{actual_port} "
        f"(data: {server.app.config.data_dir})",
        flush=True,
    )
    try:
        server.serve_forever()
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
