"""SQLite persistence layer for TradeScout settings, search tasks, and leads."""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

from tradescout.config import (
    DEFAULT_SETTINGS,
    SECRET_FIELDS,
    is_masked_placeholder,
    mask_secret,
)


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Database:
    """Thread-safe SQLite repository for settings, tasks, and B2B leads."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_schema()
        if os.name == "posix" and self.db_path.exists():
            try:
                os.chmod(self.db_path, 0o600)
            except OSError:
                pass

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            conn = sqlite3.connect(str(self.db_path), timeout=30.0, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON;")
            conn.execute("PRAGMA journal_mode = WAL;")
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS search_tasks (
                    id TEXT PRIMARY KEY,
                    industry TEXT NOT NULL,
                    country TEXT NOT NULL,
                    keywords TEXT NOT NULL DEFAULT '',
                    search_provider TEXT NOT NULL,
                    llm_model TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'pending',
                    progress INTEGER NOT NULL DEFAULT 0,
                    total_steps INTEGER NOT NULL DEFAULT 4,
                    current_step TEXT NOT NULL DEFAULT '',
                    queries_json TEXT NOT NULL DEFAULT '[]',
                    logs_json TEXT NOT NULL DEFAULT '[]',
                    leads_count INTEGER NOT NULL DEFAULT 0,
                    error_message TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    finished_at TEXT NOT NULL DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS leads (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_id TEXT,
                    company_name TEXT NOT NULL,
                    website TEXT NOT NULL DEFAULT '',
                    domain TEXT NOT NULL DEFAULT '',
                    country TEXT NOT NULL DEFAULT '',
                    industry TEXT NOT NULL DEFAULT '',
                    contact_person TEXT NOT NULL DEFAULT '',
                    email TEXT NOT NULL DEFAULT '',
                    source_url TEXT NOT NULL DEFAULT '',
                    source_provider TEXT NOT NULL DEFAULT '',
                    notes TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'new',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    deleted_at TEXT NOT NULL DEFAULT '',
                    FOREIGN KEY (task_id) REFERENCES search_tasks(id) ON DELETE SET NULL
                );

                CREATE INDEX IF NOT EXISTS idx_leads_domain ON leads(domain);
                CREATE INDEX IF NOT EXISTS idx_leads_task_id ON leads(task_id);
                CREATE INDEX IF NOT EXISTS idx_leads_country ON leads(country);
                CREATE INDEX IF NOT EXISTS idx_leads_industry ON leads(industry);

                CREATE TABLE IF NOT EXISTS search_cache (
                    cache_key TEXT PRIMARY KEY,
                    provider TEXT NOT NULL,
                    query TEXT NOT NULL,
                    country TEXT NOT NULL DEFAULT '',
                    language TEXT NOT NULL DEFAULT '',
                    num_results INTEGER NOT NULL DEFAULT 0,
                    results_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_search_cache_created ON search_cache(created_at);
                """
            )
            # Ensure default settings exist without overwriting existing values
            now = utc_now_iso()
            for key, default_val in DEFAULT_SETTINGS.items():
                conn.execute(
                    "INSERT OR IGNORE INTO settings (key, value_json, updated_at) VALUES (?, ?, ?)",
                    (key, json.dumps(default_val), now),
                )

            # 回收站：为旧库补充 deleted_at 字段（空字符串表示未删除）
            lead_columns = {row["name"] for row in conn.execute("PRAGMA table_info(leads)").fetchall()}
            if "deleted_at" not in lead_columns:
                conn.execute("ALTER TABLE leads ADD COLUMN deleted_at TEXT NOT NULL DEFAULT ''")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_leads_deleted ON leads(deleted_at)")

    # ------------------------------------------------------------------
    # Settings
    # ------------------------------------------------------------------

    def get_settings(self, *, mask_secrets: bool = False) -> dict[str, Any]:
        """Return full configuration dictionary, optionally masking secrets for UI."""
        result = dict(DEFAULT_SETTINGS)
        with self._connect() as conn:
            rows = conn.execute("SELECT key, value_json FROM settings").fetchall()
        for row in rows:
            try:
                result[row["key"]] = json.loads(row["value_json"])
            except json.JSONDecodeError:
                result[row["key"]] = row["value_json"]

        if mask_secrets:
            safe: dict[str, Any] = {}
            for key, val in result.items():
                if key in SECRET_FIELDS:
                    raw_str = str(val or "")
                    safe[key] = mask_secret(raw_str)
                    safe[f"has_{key}"] = bool(raw_str)
                else:
                    safe[key] = val
            return safe
        return result

    def update_settings(self, updates: dict[str, Any]) -> dict[str, Any]:
        """Persist settings updates. Masked secret placeholders keep existing secrets."""
        current = self.get_settings(mask_secrets=False)
        now = utc_now_iso()

        with self._connect() as conn:
            for key, value in updates.items():
                if key not in DEFAULT_SETTINGS:
                    continue
                if key in SECRET_FIELDS:
                    str_val = str(value or "").strip()
                    if is_masked_placeholder(str_val):
                        continue
                    # Empty string clears only if explicitly requested via clear_<key>
                    if str_val == "" and not updates.get(f"clear_{key}"):
                        continue
                    value = str_val
                elif isinstance(DEFAULT_SETTINGS[key], bool):
                    value = bool(value)
                elif isinstance(DEFAULT_SETTINGS[key], int):
                    value = int(value)
                elif isinstance(DEFAULT_SETTINGS[key], float):
                    value = float(value)
                else:
                    value = str(value or "").strip()

                conn.execute(
                    """
                    INSERT INTO settings (key, value_json, updated_at)
                    VALUES (?, ?, ?)
                    ON CONFLICT(key) DO UPDATE SET
                        value_json = excluded.value_json,
                        updated_at = excluded.updated_at
                    """,
                    (key, json.dumps(value), now),
                )
                current[key] = value

            # Handle explicit secret clear flags
            for secret_key in SECRET_FIELDS:
                if updates.get(f"clear_{secret_key}"):
                    conn.execute(
                        """
                        INSERT INTO settings (key, value_json, updated_at)
                        VALUES (?, ?, ?)
                        ON CONFLICT(key) DO UPDATE SET
                            value_json = excluded.value_json,
                            updated_at = excluded.updated_at
                        """,
                        (secret_key, json.dumps(""), now),
                    )
                    current[secret_key] = ""

        return self.get_settings(mask_secrets=True)

    # ------------------------------------------------------------------
    # Search Tasks
    # ------------------------------------------------------------------

    def create_task(
        self,
        *,
        industry: str,
        country: str,
        keywords: str = "",
        search_provider: str = "serper",
        llm_model: str = "",
    ) -> dict[str, Any]:
        task_id = uuid.uuid4().hex[:12]
        now = utc_now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO search_tasks (
                    id, industry, country, keywords, search_provider, llm_model,
                    status, progress, total_steps, current_step,
                    queries_json, logs_json, leads_count, error_message,
                    created_at, updated_at, finished_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'pending', 0, 4, '准备任务...', '[]', '[]', 0, '', ?, ?, '')
                """,
                (task_id, industry, country, keywords, search_provider, llm_model, now, now),
            )
        task = self.get_task(task_id)
        assert task is not None
        return task

    def update_task(
        self,
        task_id: str,
        *,
        status: str | None = None,
        progress: int | None = None,
        current_step: str | None = None,
        queries: list[str] | None = None,
        append_log: str | None = None,
        leads_count: int | None = None,
        error_message: str | None = None,
        finished: bool = False,
    ) -> None:
        now = utc_now_iso()
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM search_tasks WHERE id = ?", (task_id,)).fetchone()
            if not row:
                return

            logs = json.loads(row["logs_json"] or "[]")
            if append_log:
                logs.append(f"[{now[11:19]}] {append_log}")

            conn.execute(
                """
                UPDATE search_tasks
                SET status = ?,
                    progress = ?,
                    current_step = ?,
                    queries_json = ?,
                    logs_json = ?,
                    leads_count = ?,
                    error_message = ?,
                    updated_at = ?,
                    finished_at = ?
                WHERE id = ?
                """,
                (
                    status if status is not None else row["status"],
                    progress if progress is not None else row["progress"],
                    current_step if current_step is not None else row["current_step"],
                    json.dumps(queries, ensure_ascii=False) if queries is not None else row["queries_json"],
                    json.dumps(logs, ensure_ascii=False),
                    leads_count if leads_count is not None else row["leads_count"],
                    error_message if error_message is not None else row["error_message"],
                    now,
                    now if finished else row["finished_at"],
                    task_id,
                ),
            )

    def get_task(self, task_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM search_tasks WHERE id = ?", (task_id,)).fetchone()
        return self._task_row_to_dict(row) if row else None

    def list_tasks(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM search_tasks ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [self._task_row_to_dict(r) for r in rows]

    def delete_task(self, task_id: str) -> bool:
        """Delete a search task; its leads stay in the library with task_id set to NULL."""
        with self._connect() as conn:
            cursor = conn.execute("DELETE FROM search_tasks WHERE id = ?", (task_id,))
            return cursor.rowcount > 0

    # ------------------------------------------------------------------
    # Search result cache (avoids duplicate paid API calls)
    # ------------------------------------------------------------------

    def get_cached_search(self, cache_key: str, max_age_hours: float) -> list[dict[str, Any]] | None:
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=max_age_hours)).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )
        with self._connect() as conn:
            row = conn.execute(
                "SELECT results_json FROM search_cache WHERE cache_key = ? AND created_at >= ?",
                (cache_key, cutoff),
            ).fetchone()
        if not row:
            return None
        try:
            payload = json.loads(row["results_json"])
        except (TypeError, ValueError):
            return None
        return payload if isinstance(payload, list) else None

    def save_cached_search(
        self,
        *,
        cache_key: str,
        provider: str,
        query: str,
        country: str,
        language: str,
        num_results: int,
        results: list[dict[str, Any]],
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO search_cache
                    (cache_key, provider, query, country, language, num_results, results_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    cache_key,
                    provider,
                    query,
                    country,
                    language,
                    int(num_results),
                    json.dumps(results, ensure_ascii=False),
                    utc_now_iso(),
                ),
            )

    def clear_expired_search_cache(self, older_than_hours: float) -> int:
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=older_than_hours)).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )
        with self._connect() as conn:
            cursor = conn.execute("DELETE FROM search_cache WHERE created_at < ?", (cutoff,))
            return cursor.rowcount

    @staticmethod
    def _task_row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "industry": row["industry"],
            "country": row["country"],
            "keywords": row["keywords"],
            "search_provider": row["search_provider"],
            "llm_model": row["llm_model"],
            "status": row["status"],
            "progress": row["progress"],
            "total_steps": row["total_steps"],
            "current_step": row["current_step"],
            "queries": json.loads(row["queries_json"] or "[]"),
            "logs": json.loads(row["logs_json"] or "[]"),
            "leads_count": row["leads_count"],
            "error_message": row["error_message"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "finished_at": row["finished_at"],
        }

    # ------------------------------------------------------------------
    # Leads
    # ------------------------------------------------------------------

    def upsert_lead(self, lead: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        """Insert a lead or merge missing fields into an existing domain match.

        Returns (lead_dict, created_new).
        """
        now = utc_now_iso()
        domain = str(lead.get("domain") or "").strip().lower()
        company_name = str(lead.get("company_name") or "").strip()
        if not company_name:
            company_name = domain or "Unknown Company"

        with self._connect() as conn:
            existing = None
            if domain:
                existing = conn.execute(
                    "SELECT * FROM leads WHERE domain = ? ORDER BY id ASC LIMIT 1",
                    (domain,),
                ).fetchone()

            if existing:
                merged = {
                    "company_name": existing["company_name"] or company_name,
                    "website": existing["website"] or str(lead.get("website") or "").strip(),
                    "country": existing["country"] or str(lead.get("country") or "").strip(),
                    "industry": existing["industry"] or str(lead.get("industry") or "").strip(),
                    "contact_person": existing["contact_person"] or str(lead.get("contact_person") or "").strip(),
                    "email": existing["email"] or str(lead.get("email") or "").strip(),
                    "source_url": existing["source_url"] or str(lead.get("source_url") or "").strip(),
                    "source_provider": existing["source_provider"] or str(lead.get("source_provider") or "").strip(),
                    "notes": existing["notes"] or str(lead.get("notes") or "").strip(),
                }
                # If existing has generic name and new has better name, prefer non-domain name
                new_name = company_name
                if new_name and existing["company_name"].lower() == domain and new_name.lower() != domain:
                    merged["company_name"] = new_name

                conn.execute(
                    """
                    UPDATE leads
                    SET task_id = COALESCE(?, task_id),
                        company_name = ?,
                        website = ?,
                        country = ?,
                        industry = ?,
                        contact_person = ?,
                        email = ?,
                        source_url = ?,
                        source_provider = ?,
                        notes = ?,
                        updated_at = ?,
                        deleted_at = ''
                    WHERE id = ?
                    """,
                    (
                        lead.get("task_id"),
                        merged["company_name"],
                        merged["website"],
                        merged["country"],
                        merged["industry"],
                        merged["contact_person"],
                        merged["email"],
                        merged["source_url"],
                        merged["source_provider"],
                        merged["notes"],
                        now,
                        existing["id"],
                    ),
                )
                row = conn.execute("SELECT * FROM leads WHERE id = ?", (existing["id"],)).fetchone()
                return dict(row), False

            cursor = conn.execute(
                """
                INSERT INTO leads (
                    task_id, company_name, website, domain, country, industry,
                    contact_person, email, source_url, source_provider,
                    notes, status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    lead.get("task_id"),
                    company_name,
                    str(lead.get("website") or "").strip(),
                    domain,
                    str(lead.get("country") or "").strip(),
                    str(lead.get("industry") or "").strip(),
                    str(lead.get("contact_person") or "").strip(),
                    str(lead.get("email") or "").strip(),
                    str(lead.get("source_url") or "").strip(),
                    str(lead.get("source_provider") or "").strip(),
                    str(lead.get("notes") or "").strip(),
                    str(lead.get("status") or "new").strip(),
                    now,
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM leads WHERE id = ?", (cursor.lastrowid,)).fetchone()
            return dict(row), True

    def list_leads(
        self,
        *,
        q: str = "",
        country: str = "",
        industry: str = "",
        status: str = "",
        task_id: str = "",
        has_email: bool = False,
        trash: bool = False,
        limit: int = 200,
        offset: int = 0,
    ) -> dict[str, Any]:
        clauses: list[str] = ["deleted_at != ''" if trash else "deleted_at = ''"]
        params: list[Any] = []

        if q:
            like = f"%{q.strip()}%"
            clauses.append(
                "(company_name LIKE ? OR website LIKE ? OR email LIKE ? OR contact_person LIKE ? OR notes LIKE ?)"
            )
            params.extend([like, like, like, like, like])
        if country:
            clauses.append("country LIKE ?")
            params.append(f"%{country.strip()}%")
        if industry:
            clauses.append("industry LIKE ?")
            params.append(f"%{industry.strip()}%")
        if status:
            clauses.append("status = ?")
            params.append(status.strip())
        if task_id:
            clauses.append("task_id = ?")
            params.append(task_id.strip())
        if has_email:
            clauses.append("email != ''")

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""

        with self._connect() as conn:
            total_row = conn.execute(
                f"SELECT COUNT(*) AS cnt FROM leads {where_sql}",
                params,
            ).fetchone()
            rows = conn.execute(
                f"SELECT * FROM leads {where_sql} ORDER BY id DESC LIMIT ? OFFSET ?",
                [*params, limit, offset],
            ).fetchall()

        return {
            "total": int(total_row["cnt"]) if total_row else 0,
            "items": [dict(r) for r in rows],
        }

    def update_lead(self, lead_id: int, updates: dict[str, Any]) -> dict[str, Any] | None:
        allowed = {
            "company_name",
            "website",
            "country",
            "industry",
            "contact_person",
            "email",
            "source_url",
            "source_provider",
            "notes",
            "status",
        }
        fields = {k: str(v or "").strip() for k, v in updates.items() if k in allowed}
        if not fields:
            return self.get_lead(lead_id)

        fields["updated_at"] = utc_now_iso()
        set_sql = ", ".join(f"{k} = ?" for k in fields)
        with self._connect() as conn:
            conn.execute(
                f"UPDATE leads SET {set_sql} WHERE id = ?",
                [*fields.values(), lead_id],
            )
            row = conn.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone()
        return dict(row) if row else None

    def get_lead(self, lead_id: int) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone()
        return dict(row) if row else None

    def delete_lead(self, lead_id: int, *, purge: bool = False) -> bool:
        """Move a lead to the recycle bin, or permanently delete it when purge=True."""
        with self._connect() as conn:
            if purge:
                cursor = conn.execute(
                    "DELETE FROM leads WHERE id = ? AND deleted_at != ''",
                    (lead_id,),
                )
            else:
                now = utc_now_iso()
                cursor = conn.execute(
                    "UPDATE leads SET deleted_at = ?, updated_at = ? WHERE id = ? AND deleted_at = ''",
                    (now, now, lead_id),
                )
            return cursor.rowcount > 0

    def restore_lead(self, lead_id: int) -> dict[str, Any] | None:
        """Restore a soft-deleted lead from the recycle bin."""
        now = utc_now_iso()
        with self._connect() as conn:
            cursor = conn.execute(
                "UPDATE leads SET deleted_at = '', updated_at = ? WHERE id = ? AND deleted_at != ''",
                (now, lead_id),
            )
            if cursor.rowcount == 0:
                return None
            row = conn.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone()
        return dict(row) if row else None

    def purge_trashed_leads(self) -> int:
        """Permanently delete every lead currently in the recycle bin."""
        with self._connect() as conn:
            cursor = conn.execute("DELETE FROM leads WHERE deleted_at != ''")
            return cursor.rowcount

    def get_stats(self) -> dict[str, int]:
        with self._connect() as conn:
            total_leads = conn.execute("SELECT COUNT(*) FROM leads WHERE deleted_at = ''").fetchone()[0]
            with_email = conn.execute(
                "SELECT COUNT(*) FROM leads WHERE deleted_at = '' AND email != ''"
            ).fetchone()[0]
            starred = conn.execute(
                "SELECT COUNT(*) FROM leads WHERE deleted_at = '' AND status = 'starred'"
            ).fetchone()[0]
            trashed = conn.execute("SELECT COUNT(*) FROM leads WHERE deleted_at != ''").fetchone()[0]
            total_tasks = conn.execute("SELECT COUNT(*) FROM search_tasks").fetchone()[0]
        return {
            "total_leads": int(total_leads),
            "with_email": int(with_email),
            "starred": int(starred),
            "trashed": int(trashed),
            "total_tasks": int(total_tasks),
        }
