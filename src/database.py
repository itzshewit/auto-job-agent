"""Async SQLite persistence layer (WAL mode, concurrent harvester+bot safe)."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import aiosqlite
from contextlib import asynccontextmanager

from config import get_settings

log = logging.getLogger(__name__)

SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA busy_timeout=5000;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    external_id TEXT,
    ats_provider TEXT,
    company TEXT,
    title TEXT,
    location TEXT,
    url TEXT UNIQUE NOT NULL,
    apply_url TEXT NOT NULL,
    description_raw TEXT,
    match_score INTEGER,
    match_reasoning TEXT,
    drafted_answers_json TEXT,
    status TEXT DEFAULT 'DISCOVERED',
    screenshot_path TEXT,
    error_log TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    posted_at TEXT
    ,discovered_at TEXT
    ,applied_at TEXT
    ,confirmation_reference TEXT
    ,follow_up_date TEXT
    ,recruiter_contact TEXT
    ,next_action TEXT
);

CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);
CREATE INDEX IF NOT EXISTS idx_jobs_provider ON jobs(ats_provider);
CREATE INDEX IF NOT EXISTS idx_jobs_created ON jobs(created_at);

CREATE TABLE IF NOT EXISTS ats_sources (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    provider TEXT NOT NULL,
    company_slug TEXT NOT NULL,
    last_scraped_at TIMESTAMP,
    active BOOLEAN DEFAULT 1,
    UNIQUE(provider, company_slug)
);

CREATE TABLE IF NOT EXISTS system_state (
    key TEXT PRIMARY KEY,
    value TEXT
);
"""

JOB_STATUSES = {
    "DISCOVERED",
    "VERIFIED",
    "SHORTLISTED",
    "APPLICATION_PREPARED",
    "FILTERED_OUT",
    "PENDING_APPROVAL",
    "AUTO_QUEUED",
    "APPLIED",
    "FAILED",
    "SKIPPED",
    "MANUAL_ONLY",
    "CONFIRMATION_RECEIVED",
    "FOLLOW_UP_REQUIRED",
    "ASSESSMENT",
    "INTERVIEW",
    "REJECTED",
    "OFFER",
}


class Database:
    def __init__(self, path: Path | None = None):
        self.path = path or get_settings().db_path
        self.path.parent.mkdir(parents=True, exist_ok=True)

    async def connect(self) -> aiosqlite.Connection:
        conn = await aiosqlite.connect(self.path)
        conn.row_factory = aiosqlite.Row
        await conn.execute("PRAGMA journal_mode=WAL")
        await conn.execute("PRAGMA busy_timeout=5000")
        await conn.execute("PRAGMA foreign_keys=ON")
        return conn

    @asynccontextmanager
    async def session(self):
        """Yield an open connection, closed on exit. Safe for repeated use."""
        conn = await self.connect()
        try:
            yield conn
        finally:
            await conn.close()

    async def init(self) -> None:
        async with self.session() as conn:
            await conn.executescript(SCHEMA)
            # Lightweight, additive migrations for installations created by
            # earlier releases. SQLite has no ADD COLUMN IF NOT EXISTS.
            for col in (
                "posted_at TEXT", "discovered_at TEXT", "applied_at TEXT",
                "confirmation_reference TEXT", "follow_up_date TEXT",
                "recruiter_contact TEXT", "next_action TEXT",
            ):
                try:
                    await conn.execute(f"ALTER TABLE jobs ADD COLUMN {col}")
                except Exception:
                    pass
            await conn.commit()

    # ---------- jobs ----------

    async def upsert_job(self, job: dict[str, Any]) -> int | None:
        """Insert job if URL unseen. Returns new row id, or None if duplicate."""
        drafted_json = None
        if "drafted_answers" in job:
            drafted_json = json.dumps(job["drafted_answers"])
        async with self.session() as conn:
            cur = await conn.execute(
                """INSERT OR IGNORE INTO jobs
                   (external_id, ats_provider, company, title, location, url,
                    apply_url, description_raw, status, posted_at, discovered_at,
                    drafted_answers_json)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    job.get("external_id"),
                    job.get("ats_provider"),
                    job.get("company"),
                    job.get("title"),
                    job.get("location"),
                    job["url"],
                    job["apply_url"],
                    job.get("description_raw"),
                    job.get("status", "DISCOVERED"),
                    job.get("posted_at") or None,
                    datetime.now(timezone.utc).isoformat(),
                    drafted_json,
                ),
            )
            await conn.commit()
            return cur.lastrowid if cur.rowcount else None

    async def get_job(self, job_id: int) -> dict[str, Any] | None:
        async with self.session() as conn:
            cur = await conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,))
            row = await cur.fetchone()
            return dict(row) if row else None

    async def get_job_by_url(self, url: str) -> dict[str, Any] | None:
        async with self.session() as conn:
            cur = await conn.execute("SELECT * FROM jobs WHERE url=?", (url,))
            row = await cur.fetchone()
            return dict(row) if row else None

    async def update_job(self, job_id: int, **fields: Any) -> None:
        if not fields:
            return
        if "drafted_answers" in fields:
            fields["drafted_answers_json"] = json.dumps(fields.pop("drafted_answers"))
        fields["updated_at"] = datetime.now(timezone.utc).isoformat()
        cols = ", ".join(f"{k}=?" for k in fields)
        async with self.session() as conn:
            await conn.execute(f"UPDATE jobs SET {cols} WHERE id=?", (*fields.values(), job_id))
            await conn.commit()

    async def set_status(self, job_id: int, status: str, error: str | None = None) -> None:
        fields: dict[str, Any] = {"status": status}
        if error is not None:
            fields["error_log"] = error
        await self.update_job(job_id, **fields)

    async def pending_jobs(self, statuses: tuple[str, ...] | None = None) -> list[dict[str, Any]]:
        statuses = statuses or ("PENDING_APPROVAL", "AUTO_QUEUED")
        marks = ",".join("?" for _ in statuses)
        async with self.session() as conn:
            cur = await conn.execute(
                f"SELECT * FROM jobs WHERE status IN ({marks}) ORDER BY match_score DESC",
                statuses,
            )
            return [dict(r) for r in await cur.fetchall()]

    async def reeval_candidates(self, limit: int = 120) -> list[dict[str, Any]]:
        """Previously scored jobs worth re-evaluating under newer prompts:
        pending-review and filtered-out rows that already have a match_score.

        Jobs from the last 14 days sort first — they are the recoverable
        heuristic-scored backlog; older rows fill whatever capacity remains.
        """
        async with self.session() as conn:
            cur = await conn.execute(
                "SELECT * FROM jobs WHERE status IN ('PENDING_APPROVAL','FILTERED_OUT','MANUAL_ONLY') "
                "AND match_score IS NOT NULL AND match_score >= 40 "
                "ORDER BY (created_at >= datetime('now','-14 days')) DESC, "
                "match_score DESC LIMIT ?",
                (limit,),
            )
            return [dict(r) for r in await cur.fetchall()]

    async def jobs_by_status(self, status: str, limit: int = 100) -> list[dict[str, Any]]:
        async with self.session() as conn:
            cur = await conn.execute(
                "SELECT * FROM jobs WHERE status=? "
                "ORDER BY COALESCE(match_score,0) DESC, created_at DESC LIMIT ?",
                (status, limit),
            )
            return [dict(r) for r in await cur.fetchall()]

    async def count_today(self, status: str | None = None) -> int:
        today = datetime.now(timezone.utc).date().isoformat()
        q = "SELECT COUNT(*) c FROM jobs WHERE created_at >= ?"
        args: tuple[Any, ...] = (today,)
        if status:
            q += " AND status=?"
            args += (status,)
        async with self.session() as conn:
            cur = await conn.execute(q, args)
            row = await cur.fetchone()
            return int(row["c"]) if row else 0

    async def status_counts(self) -> dict[str, int]:
        async with self.session() as conn:
            cur = await conn.execute("SELECT status, COUNT(*) c FROM jobs GROUP BY status")
            return {r["status"]: r["c"] for r in await cur.fetchall()}

    async def provider_counts(self) -> dict[str, int]:
        async with self.session() as conn:
            cur = await conn.execute(
                "SELECT ats_provider, COUNT(*) c FROM jobs GROUP BY ats_provider"
            )
            return {r["ats_provider"] or "unknown": r["c"] for r in await cur.fetchall()}

    async def discovered_today(self) -> int:
        return await self.count_today()

    # ---------- ats_sources ----------

    async def add_source(self, provider: str, slug: str) -> bool:
        async with self.session() as conn:
            cur = await conn.execute(
                """INSERT OR IGNORE INTO ats_sources (provider, company_slug)
                   VALUES (?,?)""",
                (provider, slug),
            )
            await conn.commit()
            return cur.rowcount > 0

    async def active_sources(self, provider: str | None = None) -> list[dict[str, Any]]:
        # oldest-scraped first so every board rotates through the per-run
        # batch limit instead of the same first N slugs being fetched forever
        q = ("SELECT * FROM ats_sources WHERE active=1 "
             "ORDER BY COALESCE(last_scraped_at,'') ASC")
        args: tuple[Any, ...] = ()
        if provider:
            # provider filter must go into WHERE, not after ORDER BY
            q = ("SELECT * FROM ats_sources WHERE active=1 AND provider=? "
                 "ORDER BY COALESCE(last_scraped_at,'') ASC")
            args = (provider,)
        async with self.session() as conn:
            cur = await conn.execute(q, args)
            return [dict(r) for r in await cur.fetchall()]

    async def deactivate_source(self, provider: str, slug: str) -> None:
        """Permanently retire a dead board slug (404s) so we stop retrying it."""
        async with self.session() as conn:
            await conn.execute(
                "UPDATE ats_sources SET active=0 WHERE provider=? AND company_slug=?",
                (provider, slug),
            )
            await conn.commit()

    async def mark_source_scraped(self, source_id: int) -> None:
        async with self.session() as conn:
            await conn.execute(
                "UPDATE ats_sources SET last_scraped_at=CURRENT_TIMESTAMP WHERE id=?",
                (source_id,),
            )
            await conn.commit()

    async def seed_sources(self, targets: dict[str, Any]) -> None:
        keymap = {
            "greenhouse": "greenhouse_boards",
            "lever": "lever_boards",
            "ashby": "ashby_boards",
            "smartrecruiters": "smartrecruiters_boards",
            "recruitee": "recruitee_boards",
            "personio": "personio_boards",
            "workable": "workable_boards",
            "teamtailor": "teamtailor_boards",
        }
        for provider, key in keymap.items():
            for slug in targets.get(key, []):
                await self.add_source(provider, slug)

    # ---------- system_state ----------

    async def get_state(self, key: str, default: str | None = None) -> str | None:
        async with self.session() as conn:
            cur = await conn.execute("SELECT value FROM system_state WHERE key=?", (key,))
            row = await cur.fetchone()
            return row["value"] if row else default

    async def set_state(self, key: str, value: str) -> None:
        async with self.session() as conn:
            await conn.execute(
                "INSERT INTO system_state (key,value) VALUES (?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value),
            )
            await conn.commit()

    async def is_paused(self) -> bool:
        return (await self.get_state("is_paused", "0")) == "1"

    async def set_paused(self, paused: bool) -> None:
        await self.set_state("is_paused", "1" if paused else "0")

    @staticmethod
    def _today_utc() -> str:
        return datetime.now(timezone.utc).date().isoformat()

    async def applied_today_count(self) -> int:
        """Applications recorded since 00:00 UTC.

        The counter self-heals on read: whenever the stored date is stale the
        counter is reset, so dashboard/cap checks can never report yesterday's
        total as today's.
        """
        today = self._today_utc()
        if await self.get_state("daily_count_date", "") != today:
            await self.set_state("daily_count_date", today)
            await self.set_state("daily_applied_count", "0")
        return int(await self.get_state("daily_applied_count", "0") or 0)

    async def record_application(self) -> int:
        """Increment daily counter (resets on UTC date change). Returns new count."""
        today = self._today_utc()
        last = await self.get_state("daily_count_date", "")
        if last != today:
            await self.set_state("daily_count_date", today)
            await self.set_state("daily_applied_count", "0")
        count = await self.applied_today_count() + 1
        await self.set_state("daily_applied_count", str(count))
        return count

    async def record_submission(
        self, job_id: int, *, confirmation_reference: str = "",
        follow_up_date: str = "", next_action: str = "Monitor for confirmation or recruiter response",
    ) -> None:
        """Persist the application lifecycle facts only after a verified submit."""
        await self.update_job(
            job_id, applied_at=datetime.now(timezone.utc).isoformat(),
            confirmation_reference=confirmation_reference or None,
            follow_up_date=follow_up_date or None, next_action=next_action,
        )
