"""aiogram Bot + Dispatcher initialization with error boundary."""

from __future__ import annotations

import asyncio
import logging

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.types import ErrorEvent

from config import get_settings
from database import Database
from .handlers import router
from .notifications import crash_alert

log = logging.getLogger(__name__)


def create_bot() -> Bot:
    return Bot(
        token=get_settings().telegram_bot_token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )


def create_dispatcher(db: Database | None = None) -> Dispatcher:
    dp = Dispatcher()
    dp["db"] = db or Database()
    dp.include_router(router)

    @dp.error()
    async def on_error(event: ErrorEvent) -> None:
        log.exception("Unhandled bot error", exc_info=event.exception)
        s = get_settings()
        if s.admin_telegram_id:
            try:
                await event.bot.send_message(
                    s.admin_telegram_id, crash_alert(event.exception, "bot")
                )
            except Exception:
                pass

    return dp


async def run_bot() -> None:
    s = get_settings()
    if not s.telegram_bot_token:
        raise RuntimeError("TELEGRAM_BOT_TOKEN not set in .env")
    bot = create_bot()
    dp = create_dispatcher()
    await dp["db"].init()
    log.info("Starting Telegram bot polling…")
    try:
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    finally:
        await bot.session.close()
