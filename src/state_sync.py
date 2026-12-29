"""Sync SQLite state <-> JSON files in a git-backed state directory.

Used by the GitHub Actions pipeline so the stateless runner can persist the
jobs database cache AND expose dashboard-readable JSON (jobs.json,
overview.json, last_run.json) plus receive dashboard writes
(overrides.json, controls.json, profile.json lives in the data repo root).

Usage:
  python src/state_sync.py import   # apply overrides/controls into DB
  python src/state_sync.py export   # dump DB -> state JSON files
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from config import BASE_DIR, get_settings, load_profile  # noqa: E402
from database import Database  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("state_sync")

STATE_DIR = Path(os.environ.get("STATE_DIR", BASE_DIR / "state"))
MAX_EXPORTED_JOBS = 6000
SLIM_FIELDS = [
    "id", "external_id", "ats_provider", "company", "title", "location",
    "url", "apply_url", "match_score", "match_reasoning", "status",
    "screenshot_path", "error_log", "created_at", "updated_at", "posted_at",
    "drafted_answers_json",
]
# Lifecycle rows are always exported in full — never evicted by the cap.
LIFECYCLE_STATUSES = (
    "APPLIED", "INTERVIEW", "OFFER", "REJECTED_BY_COMPANY",
    "AUTO_QUEUED", "PENDING_APPROVAL", "MANUAL_ONLY",
)
_SLIM_COLS = ", ".join(SLIM_FIELDS)


def _read_json(name: str, default):
    p = STATE_DIR / name
    if not p.exists():
        return default
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception as e:
        log.warning("bad %s: %s", name, e)
        return default


def _write_json(name: str, data) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    (STATE_DIR / name).write_text(
        json.dumps(data, ensure_ascii=False), encoding="utf-8"
    )


async def import_state(db: Database) -> None:
    """Apply dashboard-written overrides + controls into the live DB."""
    # controls.json -> pause flag
    controls = _read_json("controls.json", {})
    if "paused" in controls:
        await db.set_paused(bool(controls["paused"]))
        log.info("pause state from dashboard: %s", controls["paused"])

    # overrides.json -> job status changes made on the dashboard
    overrides = _read_json("overrides.json", {})
    applied = 0
    for job_id_s, fields in (overrides or {}).items():
        try:
            job_id = int(job_id_s)
        except (TypeError, ValueError):
            continue
        if not isinstance(fields, dict):
            continue
        allowed = {"status", "note"}
        kw = {}
        if fields.get("status"):
            kw["status"] = str(fields["status"])
        if fields.get("note"):
            kw["error_log"] = str(fields["note"])
        kw = {k: v for k, v in kw.items() if k in allowed or k == "error_log"}
        if kw:
            await db.update_job(job_id, **kw)
            applied += 1
    if applied:
        log.info("applied %d dashboard overrides", applied)
        _write_json("overrides.json", {})


async def export_state(db: Database, run_stats: dict | None = None) -> None:
    """Dump DB -> dashboard JSON files."""
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    s = get_settings()

    # pipeline steps write their stats to logs/*.json — merge them so the
    # dashboard "agent activity" panel works without workflow changes
    if run_stats is None:
        run_stats = {}
        for key, fn in (("harvester", "harvest_stats.json"),
                        ("apply_runner", "apply_stats.json")):
            p = BASE_DIR / "logs" / fn
            if p.exists():
                try:
                    run_stats[key] = json.loads(p.read_text(encoding="utf-8"))
                except Exception:
                    pass
        # flat keys the dashboard reads directly
        h = run_stats.get("harvester") or {}
        for k, v in h.items():
            run_stats.setdefault(k, v)
        a = run_stats.get("apply_runner") or {}
        run_stats["applied"] = a.get("applied", 0)
        run_stats["manual"] = a.get("manual", 0) + h.get("manual", 0)

    async with db.session() as conn:
        # 1) ALL lifecycle rows — the dashboard must never lose applied/
        #    interview/offer/pending records to the discovery cap.
        ph = ",".join("?" for _ in LIFECYCLE_STATUSES)
        cur = await conn.execute(
            f"SELECT {_SLIM_COLS} FROM jobs WHERE status IN ({ph}) "
            "ORDER BY updated_at DESC",
            LIFECYCLE_STATUSES,
        )
        lifecycle_rows = [dict(r) for r in await cur.fetchall()]
        lifecycle_ids = [r["id"] for r in lifecycle_rows]

        # 2) Discovery rows (newest first) fill the remaining cap.
        if lifecycle_ids:
            id_ph = ",".join("?" for _ in lifecycle_ids)
            cur = await conn.execute(
                f"SELECT {_SLIM_COLS} FROM jobs WHERE id NOT IN ({id_ph}) "
                "ORDER BY created_at DESC LIMIT ?",
                (*lifecycle_ids, MAX_EXPORTED_JOBS),
            )
        else:
            cur = await conn.execute(
                f"SELECT {_SLIM_COLS} FROM jobs "
                "ORDER BY created_at DESC LIMIT ?",
                (MAX_EXPORTED_JOBS,),
            )
        discovery_rows = [dict(r) for r in await cur.fetchall()]

    rows = lifecycle_rows + discovery_rows

    for r in rows:
        try:
            r["drafted_answers"] = json.loads(r.pop("drafted_answers_json") or "{}")
        except Exception:
            r["drafted_answers"] = {}
        # keep description out of dashboard payload entirely
        r.pop("description_raw", None)

    _write_json("jobs.json", {"jobs": rows, "exported_at": _now()})

    status_counts: dict[str, int] = {}
    provider_counts: dict[str, int] = {}
    for r in rows:
        status_counts[r["status"]] = status_counts.get(r["status"], 0) + 1
        provider_counts[r["ats_provider"]] = provider_counts.get(r["ats_provider"], 0) + 1

    applied_today = await db.applied_today_count()
    # today's applied jobs for the dashboard "agent activity" summary
    today_applied: list[dict] = []
    try:
        async with db.session() as conn:
            cur = await conn.execute(
                "SELECT company, title, location, apply_url, match_score, updated_at "
                "FROM jobs WHERE status='APPLIED' AND updated_at >= date('now') "
                "ORDER BY updated_at DESC LIMIT 50"
            )
            today_applied = [dict(r) for r in await cur.fetchall()]
    except Exception as e:
        log.warning("today_applied query failed: %s", e)
    try:
        from llm.client import get_llm_client
        llm_enabled = bool(get_llm_client().providers)
    except Exception:
        llm_enabled = False
    overview = {
        "status_counts": status_counts,
        "provider_counts": provider_counts,
        "scraped_today": await db.discovered_today(),
        "pending_approvals": status_counts.get("PENDING_APPROVAL", 0)
        + status_counts.get("AUTO_QUEUED", 0),
        "applied_today": applied_today,
        "today_applied_jobs": today_applied,
        "max_applications_per_day": (
            load_profile().autonomy.max_applications_per_day
            or s.max_applications_per_day
        ),
        "paused": await db.is_paused(),
        "dry_run": s.dry_run,
        "last_harvest": await db.get_state("last_harvest", "") or _now(),
        "llm_enabled": llm_enabled,
        "total_jobs": len(rows),
    }
    if run_stats:
        overview["last_run_stats"] = run_stats
    _write_json("overview.json", overview)

    # activity tail for the dashboard Activity tab
    logs = {}
    for name in ("harvester", "apply_runner", "bot"):
        p = BASE_DIR / "logs" / f"{name}.log"
        if p.exists():
            lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
            logs[name] = lines[-120:]
        else:
            logs[name] = []
    _write_json("last_run.json", {
        "finished_at": _now(),
        "stats": run_stats or {},
        "logs": logs,
    })
    log.info("exported %d jobs to %s", len(rows), STATE_DIR)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


async def _main() -> None:
    mode = sys.argv[1] if len(sys.argv) > 1 else "export"
    db = Database()
    await db.init()
    if mode == "import":
        await import_state(db)
    else:
        await export_state(db)


if __name__ == "__main__":
    asyncio.run(_main())
