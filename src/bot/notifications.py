"""Telegram message & screenshot formatters for job cards."""

from __future__ import annotations

from pathlib import Path

from aiogram.types import FSInputFile, InlineKeyboardButton, InlineKeyboardMarkup

from config import Profile


def job_caption(job: dict, profile: Profile | None = None) -> str:
    score = job.get("match_score")
    score_str = f"{score}/100" if score is not None else "unscored"
    lines = [
        f"💼 <b>{_esc(job.get('company',''))}</b> — {_esc(job.get('title',''))}",
        f"📍 { _esc(job.get('location') or 'Remote') }  •  🏷 { _esc(job.get('ats_provider','')) }  •  ⭐ {score_str}",
        "",
    ]
    reasoning = job.get("match_reasoning")
    if reasoning:
        lines += [f"🧠 <i>{_esc(reasoning)}</i>", ""]
    answers = job.get("drafted_answers_json")
    if answers:
        lines.append("<b>Drafted answers:</b>")
        lines.append(f"<code>{_esc(str(answers)[:1500])}</code>")
    lines.append("")
    lines.append(f"🔗 {job.get('apply_url') or job.get('url')}")
    return "\n".join(lines)


def _esc(s: str) -> str:
    return (s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def job_keyboard(job_id: int, apply_url: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="✅ Submit Now", callback_data=f"submit:{job_id}"),
            InlineKeyboardButton(text="🔄 Redraft Answers", callback_data=f"redraft:{job_id}"),
        ],
        [
            InlineKeyboardButton(text="❌ Skip", callback_data=f"skip:{job_id}"),
            InlineKeyboardButton(text="🔗 Open Link", url=apply_url),
        ],
    ])


def screenshot_file(path: str | None) -> FSInputFile | None:
    if not path:
        return None
    p = Path(path)
    return FSInputFile(p) if p.exists() else None


def status_text(
    *,
    scraped_today: int,
    pending: int,
    applied_today: int,
    max_per_day: int,
    paused: bool,
    status_counts: dict[str, int],
) -> str:
    state = "⏸ PAUSED" if paused else "▶️ RUNNING"
    counts = "\n".join(f"  • {k}: {v}" for k, v in sorted(status_counts.items())) or "  (none)"
    return (
        f"🤖 <b>auto-job-agent</b> — {state}\n\n"
        f"📥 Scraped today: <b>{scraped_today}</b>\n"
        f"⏳ Pending approval: <b>{pending}</b>\n"
        f"✅ Applied today: <b>{applied_today} / {max_per_day}</b>\n\n"
        f"<b>Status breakdown:</b>\n{counts}"
    )


def stats_text(status_counts: dict[str, int], provider_counts: dict[str, int]) -> str:
    s = "\n".join(f"  • {k}: {v}" for k, v in sorted(status_counts.items())) or "  (none)"
    p = "\n".join(f"  • {k}: {v}" for k, v in sorted(provider_counts.items())) or "  (none)"
    return f"<b>By status:</b>\n{s}\n\n<b>By ATS:</b>\n{p}"


def crash_alert(exc: BaseException, context: str = "") -> str:
    tb = "".join(__import__("traceback").format_exception(type(exc), exc, exc.__traceback__))
    return (
        f"🚨 <b>auto-job-agent crash</b>{(' — ' + context) if context else ''}\n"
        f"<pre>{_esc(tb[-3000:])}</pre>"
    )
