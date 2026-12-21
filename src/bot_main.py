"""Bot entrypoint: 24/7 Telegram controller + background apply-queue worker.

The worker polls the jobs table for AUTO_QUEUED entries and processes them
through the Playwright engine, respecting the daily cap and pause state.
"""

from __future__ import annotations

import asyncio
import logging
import sys
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from bot.app import create_bot, create_dispatcher  # noqa: E402
from bot.handlers import get_engine  # noqa: E402
from bot.notifications import crash_alert  # noqa: E402
from config import get_settings  # noqa: E402
from database import Database  # noqa: E402
from scrapers.base import JobPosting  # noqa: E402

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler(get_settings().log_dir + "/bot.log"),
    ],
)
log = logging.getLogger("bot")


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


async def _send_card(bot, db: Database, job: dict) -> None:
    from bot.notifications import job_caption, job_keyboard, screenshot_file

    s = get_settings()
    if not s.admin_telegram_id or s.admin_telegram_id < 100000:
        log.info("admin Telegram ID not configured — skipping card for job %s", job.get("id"))
        return
    text = job_caption(job)
    shot = screenshot_file(job.get("screenshot_path"))
    try:
        if shot:
            await bot.send_photo(s.admin_telegram_id, shot, caption=text[:1024])
        else:
            await bot.send_message(s.admin_telegram_id, text,
                                   reply_markup=job_keyboard(job["id"], job["apply_url"]))
            return
    except Exception:
        await bot.send_message(s.admin_telegram_id, text)
        return
    # if photo sent, keyboard needs a follow-up message
    await bot.send_message(s.admin_telegram_id, "Actions:",
                           reply_markup=job_keyboard(job["id"], job["apply_url"]))


async def queue_worker(bot, db: Database) -> None:
    """Process AUTO_QUEUED jobs through the apply engine."""
    engine = get_engine()
    s = get_settings()
    log.info("Apply-queue worker started")
    while True:
        try:
            if await db.is_paused():
                await asyncio.sleep(30)
                continue
            if await db.applied_today_count() >= s.max_applications_per_day:
                await asyncio.sleep(300)
                continue
            queued = await db.jobs_by_status("AUTO_QUEUED", limit=1)
            if not queued:
                await asyncio.sleep(20)
                continue
            job = queued[0]
            posting = _row_to_posting(job)
            log.info("Auto-applying: %s @ %s", job["title"], job["company"])

            answers = None
            import json
            raw = job.get("drafted_answers_json")
            if raw:
                try:
                    data = json.loads(raw)
                    answers = data.get("answers") or {
                        k: v for k, v in data.items() if isinstance(v, str)
                    }
                except Exception:
                    answers = None

            result = await engine.apply(posting, answers=answers or None)

            if result.success and result.status == "APPLIED":
                await db.record_application()
                await db.update_job(job["id"], status="APPLIED",
                                    screenshot_path=result.screenshot_path or "")
                await _send_card(bot, db, await db.get_job(job["id"]))
            elif result.status == "MANUAL_ONLY":
                await db.update_job(job["id"], status="MANUAL_ONLY",
                                    error_log=result.error,
                                    screenshot_path=result.screenshot_path or "")
                await _send_card(bot, db, await db.get_job(job["id"]))
            elif result.status == "DRY_RUN_OK":
                await db.update_job(job["id"], status="PENDING_APPROVAL",
                                    screenshot_path=result.screenshot_path or "")
            else:
                await db.update_job(job["id"], status="FAILED", error_log=result.error)
        except Exception as e:
            log.exception("queue worker error")
            try:
                await bot.send_message(s.admin_telegram_id, crash_alert(e, "queue_worker"))
            except Exception:
                pass
            await asyncio.sleep(60)


async def _main() -> None:
    s = get_settings()
    db = Database()
    await db.init()
    bot = create_bot()
    dp = create_dispatcher(db)
    worker = asyncio.create_task(queue_worker(bot, db))
    try:
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    finally:
        worker.cancel()
        await bot.session.close()


if __name__ == "__main__":
    try:
        asyncio.run(_main())
    except Exception as e:
        print("".join(traceback.format_exception(type(e), e, e.__traceback__)))
        raise
