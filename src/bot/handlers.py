"""aiogram handlers: commands, inline callbacks, admin gating."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import Command, CommandStart
from aiogram.types import CallbackQuery, Message

from applier.engine import ApplyEngine
from config import get_settings, load_profile
from database import Database
from llm import FormField, get_llm_client
from scrapers.base import JobPosting
from .notifications import (
    crash_alert,
    job_caption,
    job_keyboard,
    screenshot_file,
    stats_text,
    status_text,
)

log = logging.getLogger(__name__)
router = Router()

_engine: ApplyEngine | None = None


def get_engine() -> ApplyEngine:
    global _engine
    if _engine is None:
        _engine = ApplyEngine()
    return _engine


def _is_admin(message_or_cb: Message | CallbackQuery) -> bool:
    s = get_settings()
    uid = getattr(message_or_cb.from_user, "id", None)
    return s.admin_telegram_id != 0 and uid == s.admin_telegram_id


async def _deny(cb: CallbackQuery | Message) -> None:
    if isinstance(cb, CallbackQuery):
        await cb.answer("⛔ Unauthorized", show_alert=True)
    else:
        await cb.answer("⛔ Unauthorized")


# ---------------- commands ----------------

@router.message(CommandStart())
async def cmd_start(msg: Message) -> None:
    if not _is_admin(msg):
        return await _deny(msg)
    await msg.answer(
        "🤖 <b>auto-job-agent online</b>\n\n"
        "/status — dashboard\n"
        "/stats — breakdowns\n"
        "/scan — trigger a harvest run now\n"
        "/pause — pause auto submissions\n"
        "/resume — resume\n\n"
        "Job cards arrive here for approval (score 75+) or auto-apply (90+)."
    )


@router.message(Command("status"))
async def cmd_status(msg: Message, db: Database) -> None:
    if not _is_admin(msg):
        return await _deny(msg)
    s = get_settings()
    await msg.answer(
        status_text(
            scraped_today=await db.discovered_today(),
            pending=len(await db.pending_jobs()),
            applied_today=await db.applied_today_count(),
            max_per_day=s.max_applications_per_day,
            paused=await db.is_paused(),
            status_counts=await db.status_counts(),
        )
    )


@router.message(Command("stats"))
async def cmd_stats(msg: Message, db: Database) -> None:
    if not _is_admin(msg):
        return await _deny(msg)
    await msg.answer(
        stats_text(await db.status_counts(), await db.provider_counts())
    )


@router.message(Command("pause"))
async def cmd_pause(msg: Message, db: Database) -> None:
    if not _is_admin(msg):
        return await _deny(msg)
    await db.set_paused(True)
    await msg.answer("⏸ Auto submissions paused. Harvester still runs.")


@router.message(Command("resume"))
async def cmd_resume(msg: Message, db: Database) -> None:
    if not _is_admin(msg):
        return await _deny(msg)
    await db.set_paused(False)
    await msg.answer("▶️ Auto submissions resumed.")


@router.message(Command("scan"))
async def cmd_scan(msg: Message, bot: Bot) -> None:
    if not _is_admin(msg):
        return await _deny(msg)
    await msg.answer("🔍 Harvest run triggered…")
    asyncio.create_task(_run_harvest(bot))


async def _run_harvest(bot: Bot) -> None:
    """Lazy import to avoid circulars; runs the same pipeline as harvester_main."""
    try:
        from harvester_main import run_harvest

        await run_harvest()
    except Exception as e:
        log.exception("Harvest failed")
        try:
            await bot.send_message(get_settings().admin_telegram_id, crash_alert(e, "harvest"))
        except Exception:
            pass


# ---------------- callbacks ----------------

@router.callback_query(F.data.startswith("submit:"))
async def cb_submit(cb: CallbackQuery, db: Database) -> None:
    if not _is_admin(cb):
        return await _deny(cb)
    job_id = int(cb.data.split(":", 1)[1])
    job = await db.get_job(job_id)
    if not job:
        return await cb.answer("Job not found", show_alert=True)
    await cb.answer("Submitting…")
    await cb.message.edit_reply_markup()  # remove buttons while working

    s = get_settings()
    if await db.is_paused():
        await cb.message.answer("⏸ System paused — not submitting.")
        return
    if await db.applied_today_count() >= s.max_applications_per_day:
        await cb.message.answer("🚫 Daily application cap reached.")
        return

    posting = _row_to_posting(job)
    result = await get_engine().apply(posting, answers=_parse_answers(job))

    if result.success and result.status == "APPLIED":
        await db.record_application()
        await db.set_status(job_id, "APPLIED", result.error)
        if result.screenshot_path:
            await db.update_job(job_id, screenshot_path=result.screenshot_path)
        await _send_receipt(cb.bot, job, result.screenshot_path, "✅ Applied")
    elif result.status == "DRY_RUN_OK":
        await db.set_status(job_id, "PENDING_APPROVAL")
        await _send_receipt(cb.bot, job, result.screenshot_path, "🧪 DRY_RUN — filled but not submitted")
    elif result.status == "MANUAL_ONLY":
        await db.set_status(job_id, "MANUAL_ONLY", result.error)
        await _send_receipt(cb.bot, job, result.screenshot_path, f"⚠️ {result.error}")
    else:
        await db.set_status(job_id, "FAILED", result.error)
        await cb.message.answer(f"❌ Apply failed: {result.error}")


@router.callback_query(F.data.startswith("redraft:"))
async def cb_redraft(cb: CallbackQuery, db: Database) -> None:
    if not _is_admin(cb):
        return await _deny(cb)
    job_id = int(cb.data.split(":", 1)[1])
    job = await db.get_job(job_id)
    if not job:
        return await cb.answer("Job not found", show_alert=True)
    await cb.answer("Redrafting…")
    try:
        posting = _row_to_posting(job)
        # re-extract would need a browser; instead redraft cover letter + reuse stored fields
        llm = get_llm_client()
        evaluation = await llm.evaluate_job(
            company=posting.company, title=posting.title, location=posting.location,
            ats_provider=posting.ats_provider, description=posting.description_raw,
        )
        await db.update_job(
            job_id,
            match_score=evaluation.score,
            match_reasoning=evaluation.reasoning,
            drafted_answers={"tailored_cover_letter": evaluation.tailored_cover_letter,
                             "key_highlights": evaluation.key_highlights},
        )
        fresh = await db.get_job(job_id)
        await cb.message.answer(
            job_caption(fresh),
            reply_markup=job_keyboard(job_id, fresh["apply_url"]),
        )
    except Exception as e:
        await cb.message.answer(f"⚠️ Redraft failed: {e}")


@router.callback_query(F.data.startswith("skip:"))
async def cb_skip(cb: CallbackQuery, db: Database) -> None:
    if not _is_admin(cb):
        return await _deny(cb)
    job_id = int(cb.data.split(":", 1)[1])
    await db.set_status(job_id, "SKIPPED")
    await cb.answer("Skipped")
    try:
        await cb.message.edit_reply_markup()
    except Exception:
        pass


# ---------------- helpers ----------------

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


def _parse_answers(row: dict) -> dict[str, str] | None:
    import json
    raw = row.get("drafted_answers_json")
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except Exception:
        return None
    if isinstance(data, dict) and "answers" in data:
        return {str(k): str(v) for k, v in data["answers"].items()}
    if isinstance(data, dict):
        return {str(k): str(v) for k, v in data.items() if isinstance(v, (str, int, float))}
    return None


async def _send_receipt(bot: Bot, job: dict, screenshot: str | None, header: str) -> None:
    s = get_settings()
    photo = screenshot_file(screenshot)
    text = f"{header}\n\n{job_caption(job)}"
    try:
        if photo:
            await bot.send_photo(s.admin_telegram_id, photo, caption=text[:1024])
        else:
            await bot.send_message(s.admin_telegram_id, text)
    except Exception as e:
        log.warning("receipt send failed: %s", e)
        await bot.send_message(s.admin_telegram_id, text)
