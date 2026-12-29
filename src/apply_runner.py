"""Headless auto-apply runner for scheduled (GitHub Actions) execution.

Drains AUTO_QUEUED jobs through the Playwright engine without the Telegram
polling bot. Sends plain-HTTP Telegram receipts (sendMessage/sendPhoto) so
notifications keep working in cron contexts. Respects pause state, the daily
application cap, and a wall-clock budget so a run never exceeds the job limit.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import random
import re
import sys
import time
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import httpx  # noqa: E402

from bot.handlers import get_engine  # noqa: E402
from config import get_settings, load_profile  # noqa: E402
from database import Database  # noqa: E402
from scrapers.base import JobPosting  # noqa: E402

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler(get_settings().log_dir + "/apply_runner.log"),
    ],
)
log = logging.getLogger("apply_runner")

# wall-clock budget: leave margin inside the Actions job timeout
MAX_RUN_SECONDS = int(os.environ.get("APPLY_RUN_SECONDS", "1500"))
MAX_APPLIES = int(os.environ.get("APPLY_MAX_PER_RUN", "12"))
# human-like pacing between submissions (anti-bot cadence)
SPACING_MIN = float(os.environ.get("APPLY_SPACING_MIN", "360"))   # 6 min
SPACING_MAX = float(os.environ.get("APPLY_SPACING_MAX", "600"))   # 10 min


_INTERN_TITLE_RE = re.compile(
    r"\b(intern|internship|co-?op|trainee|apprentice|new[\s-]?grad|"
    r"graduate|early[\s-]?career|entry[\s-]?level|junior|associate)\b", re.I)


def _queued_job_still_tier1(job: dict) -> bool:
    """Re-verify an AUTO_QUEUED row against the Tier-1 policy at apply time.

    Rows queued before the tier recalibration (or by any buggy path) must not
    auto-submit: require a real LLM eval that chose AUTO_APPLY, TIER_1,
    CONFIRMED/LIKELY geography, experience_match, and the internship (82) /
    full-time (85) score floor. Anything else is demoted to PENDING_APPROVAL.
    """
    try:
        da = json.loads(job.get("drafted_answers_json") or "{}")
    except Exception:
        return False
    fit = da.get("fit") or {}
    if da.get("eval_source") != "llm" or fit.get("decision") != "AUTO_APPLY":
        return False
    if fit.get("tier") != "TIER_1":
        return False
    if fit.get("geographical_eligibility") not in ("CONFIRMED", "LIKELY"):
        return False
    if fit.get("experience_match") is False:
        return False
    intern = (fit.get("role_category") == "PAID_INTERNSHIP"
              or bool(_INTERN_TITLE_RE.search(job.get("title") or "")))
    floor = 82 if intern else 85
    try:
        score = int(job.get("match_score") or 0)
    except (TypeError, ValueError):
        return False
    return score >= floor


def _row_to_posting(row: dict) -> JobPosting:
    return JobPosting(
        external_id=row.get("external_id") or "",
        ats_provider=row.get("ats_provider") or "other",
        company=row.get("company") or "",
        title=row.get("title") or "",
        location=row.get("location") or "",
        url=row.get("url") or "",
        apply_url=row.get("apply_url") or row.get("url") or "",
        description_raw=row.get("description_raw") or "",
    )


def _parse_answers(row: dict) -> dict | None:
    raw = row.get("drafted_answers_json")
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except Exception:
        return None
    if isinstance(data, dict):
        if isinstance(data.get("answers"), dict):
            return data["answers"]
        return {k: v for k, v in data.items() if isinstance(v, str)}
    return None


async def _tg_send(text: str, photo_path: str | None = None) -> None:
    """Fire-and-forget Telegram notification via plain Bot API HTTP."""
    s = get_settings()
    if not (s.telegram_bot_token and s.admin_telegram_id):
        return
    base = f"https://api.telegram.org/bot{s.telegram_bot_token}"
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            if photo_path and Path(photo_path).exists():
                with open(photo_path, "rb") as f:
                    await client.post(
                        f"{base}/sendPhoto",
                        data={"chat_id": s.admin_telegram_id, "caption": text[:1024]},
                        files={"photo": f},
                    )
            else:
                await client.post(
                    f"{base}/sendMessage",
                    json={"chat_id": s.admin_telegram_id, "text": text[:4000]},
                )
    except Exception as e:
        log.warning("telegram send failed: %s", e)


async def _receipt(job: dict, header: str, shot: str | None) -> None:
    score = job.get("match_score") or "?"
    text = (
        f"{header}\n\n"
        f"💼 {job.get('title')} @ {job.get('company')}\n"
        f"📍 {job.get('location') or 'Remote'}  •  Match: {score}/100\n"
        f"🔗 {job.get('apply_url') or job.get('url')}"
    )
    await _tg_send(text, shot)


async def run() -> dict[str, int]:
    s = get_settings()
    db = Database()
    await db.init()
    engine = get_engine()
    try:
        daily_cap = load_profile().autonomy.max_applications_per_day or s.max_applications_per_day
    except Exception:
        daily_cap = s.max_applications_per_day
    stats = {"applied": 0, "manual": 0, "failed": 0, "skipped": 0}
    started = time.monotonic()

    while True:
        if time.monotonic() - started > MAX_RUN_SECONDS:
            log.info("time budget reached")
            break
        if stats["applied"] + stats["manual"] + stats["failed"] >= MAX_APPLIES:
            log.info("per-run apply cap reached")
            break
        if await db.is_paused():
            log.info("system paused — stopping")
            break
        if await db.applied_today_count() >= daily_cap:
            log.info("daily cap reached")
            break

        queued = await db.jobs_by_status("AUTO_QUEUED", limit=1)
        if not queued:
            break
        job = queued[0]
        if not _queued_job_still_tier1(job):
            log.warning(
                "AUTO_QUEUED job %s (%s @ %s, score=%s) fails Tier-1 "
                "re-verification — demoting to PENDING_APPROVAL",
                job["id"], job.get("title"), job.get("company"),
                job.get("match_score"))
            await db.update_job(
                job["id"], status="PENDING_APPROVAL",
                error_log="demoted at apply time: failed Tier-1 re-verification")
            stats["skipped"] += 1
            continue
        posting = _row_to_posting(job)
        log.info("Auto-applying: %s @ %s", job["title"], job["company"])

        # per-job tailored resume PDF (unique per application — never a generic blast)
        resume_path = None
        try:
            keywords = []
            try:
                da = json.loads(job.get("drafted_answers_json") or "{}")
                keywords = (da.get("fit") or {}).get("extracted_ats_keywords") or []
            except Exception:
                pass
            from tailoring.resume import generate_resume_pdf
            pdf, meta = await generate_resume_pdf(
                posting,
                Path(s.screenshots_path).parent / "resumes",
                keywords=keywords,
            )
            if pdf:
                resume_path = str(pdf)
                if meta:
                    try:
                        da = json.loads(job.get("drafted_answers_json") or "{}")
                        da["tailored_resume"] = meta
                        await db.update_job(job["id"], drafted_answers=da)
                    except Exception:
                        pass
        except Exception as e:
            log.warning("tailored resume failed for job %s: %s", job["id"], e)

        try:
            result = await engine.apply(
                posting, answers=_parse_answers(job), resume_path=resume_path
            )
        except Exception as e:
            log.exception("apply crashed for job %s", job["id"])
            await db.update_job(job["id"], status="FAILED",
                                error_log=f"runner exception: {e}"[:500])
            stats["failed"] += 1
            continue

        shot = result.screenshot_path or ""
        if result.success and result.status == "APPLIED":
            await db.record_application()
            from datetime import datetime, timedelta, timezone
            await db.record_submission(
                job["id"],
                follow_up_date=(datetime.now(timezone.utc) + timedelta(days=7)).date().isoformat(),
            )
            await db.update_job(job["id"], status="APPLIED",
                                screenshot_path=shot, error_log=result.error)
            await _receipt(await db.get_job(job["id"]) or job, "✅ Applied", shot)
            stats["applied"] += 1
        elif result.status == "MANUAL_ONLY":
            await db.update_job(job["id"], status="MANUAL_ONLY",
                                error_log=result.error, screenshot_path=shot)
            await _receipt(await db.get_job(job["id"]) or job,
                           f"⚠️ Manual needed: {result.error}", shot)
            stats["manual"] += 1
        elif result.status == "DRY_RUN_OK":
            await db.update_job(job["id"], status="PENDING_APPROVAL",
                                screenshot_path=shot)
            stats["skipped"] += 1
        else:
            await db.update_job(job["id"], status="FAILED",
                                error_log=result.error, screenshot_path=shot)
            stats["failed"] += 1

        # human-like pacing: randomized gap between submissions — but only
        # when another application is actually waiting (don't burn run time)
        if await db.jobs_by_status("AUTO_QUEUED", limit=1):
            gap = random.uniform(SPACING_MIN, SPACING_MAX)
            log.info("pacing next application in %.0fs", gap)
            await asyncio.sleep(gap)

    log.info("apply runner done: %s", stats)
    return stats


async def _main() -> None:
    try:
        stats = await run()
        print(json.dumps(stats))
        try:
            p = Path(get_settings().log_dir) / "apply_stats.json"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps(stats), encoding="utf-8")
        except Exception:
            pass
    except Exception:
        log.exception("apply runner fatal")
        tb = traceback.format_exc()
        await _tg_send(f"🚨 apply-runner crash\n<pre>{tb[-3000:]}</pre>")
        raise


if __name__ == "__main__":
    asyncio.run(_main())
