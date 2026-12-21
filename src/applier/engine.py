"""Playwright auto-apply orchestrator.

Guarantees browser cleanup via `async with async_playwright()` per job.
Supports DRY_RUN mode (fill everything, screenshot, never click submit) and
CAPTCHA detection (screenshot + MANUAL_ONLY instead of infinite retries).
"""

from __future__ import annotations

import asyncio
import logging
import random
import re
from dataclasses import dataclass, field
from pathlib import Path

from playwright.async_api import async_playwright

from config import get_settings, load_profile
from llm import FormField, get_llm_client
from scrapers.base import JobPosting
from .form_analyzer import extract_form_fields, fields_to_llm_schema
from .handlers import AshbyHandler, GreenhouseHandler, LeverHandler
from .handlers._common import human_delay

try:
    from playwright_stealth import Stealth
    _STEALTH = Stealth()
except Exception:  # pragma: no cover
    _STEALTH = None

log = logging.getLogger(__name__)

CAPTCHA_RE = re.compile(r"recaptcha|hcaptcha|turnstile|captcha", re.I)

HANDLERS = {
    "greenhouse": GreenhouseHandler,
    "lever": LeverHandler,
    "ashby": AshbyHandler,
}


@dataclass
class ApplyResult:
    success: bool
    status: str  # APPLIED | PENDING_APPROVAL | MANUAL_ONLY | FAILED | DRY_RUN_OK
    screenshot_path: str | None = None
    answers: dict[str, str] = field(default_factory=dict)
    error: str | None = None


class ApplyEngine:
    def __init__(self) -> None:
        self.settings = get_settings()
        self.profile = load_profile()
        self.resume_path = str(self.profile.resume_path())

    async def draft_answers(self, job: JobPosting, fields: list) -> dict[str, str]:
        """Use LLM to produce answers for extracted form fields."""
        llm_fields = [
            FormField(
                field_id=f.get("field_id", ""),
                label=f.get("label", ""),
                field_type=f.get("field_type", "text"),
                options=f.get("options", []),
                required=bool(f.get("required", False)),
            )
            for f in fields
        ]
        if not llm_fields:
            return {}
        context = f"Applying to {job.company} — {job.title} ({job.location})"
        return await get_llm_client().answer_form_fields(
            llm_fields, job_context=context
        )

    async def apply(
        self,
        job: JobPosting,
        answers: dict[str, str] | None = None,
        *,
        dry_run: bool | None = None,
        screenshot_path: Path | None = None,
    ) -> ApplyResult:
        dry = self.settings.dry_run if dry_run is None else dry_run
        provider = job.ats_provider if job.ats_provider in HANDLERS else "other"
        handler = HANDLERS.get(provider, GreenhouseHandler)()

        pw = await async_playwright().start()
        browser = None
        try:
            browser = await pw.chromium.launch(
                headless=self.settings.headless,
                args=[
                    "--no-sandbox",
                    "--disable-dev-shm-usage",
                    "--disable-blink-features=AutomationControlled",
                ],
            )
            ctx = await browser.new_context(
                user_agent=(
                    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
                ),
                viewport={"width": random.randint(1280, 1600), "height": random.randint(800, 900)},
                locale="en-US",
            )
            if _STEALTH is not None:
                try:
                    await _STEALTH.apply_stealth_async(ctx)
                except Exception:
                    pass
            page = await ctx.new_page()
            await page.goto(job.apply_url or job.url, wait_until="domcontentloaded", timeout=60000)
            await human_delay(2.0, 4.0)

            await handler.prepare(page)

            fields = await extract_form_fields(page)
            if answers is None:
                answers = await self.draft_answers(job, fields_to_llm_schema(fields))

            fill_results = await handler.fill_form(
                page, answers, fields=fields, resume_path=self.resume_path
            )
            await human_delay(1.5, 3.0)

            shot = screenshot_path or (
                self.settings.screenshots_path
                / f"{job.company}_{job.title}".replace(" ", "_")[:60]
                / f"{job.external_id or 'job'}.png"
            )
            shot.parent.mkdir(parents=True, exist_ok=True)
            await page.screenshot(path=str(shot), full_page=True)

            if await self._captcha_present(page):
                return ApplyResult(
                    success=False, status="MANUAL_ONLY",
                    screenshot_path=str(shot), answers=answers,
                    error="CAPTCHA detected — manual submission required",
                )

            if dry:
                return ApplyResult(
                    success=True, status="DRY_RUN_OK",
                    screenshot_path=str(shot), answers=answers,
                )

            # real submit
            submitted = await self._click_submit(page)
            if submitted:
                await human_delay(3.0, 6.0)
                await page.screenshot(path=str(shot), full_page=True)
                return ApplyResult(
                    success=True, status="APPLIED",
                    screenshot_path=str(shot), answers=answers,
                )
            return ApplyResult(
                success=False, status="FAILED",
                screenshot_path=str(shot), answers=answers,
                error="Submit button not found/clickable",
            )
        except Exception as e:
            log.exception("Apply failed for %s", job.url)
            return ApplyResult(success=False, status="FAILED", error=str(e)[:500])
        finally:
            if browser is not None:
                try:
                    await browser.close()
                except Exception:
                    pass
            try:
                await pw.stop()
            except Exception:
                pass
            await asyncio.sleep(0.5)  # let chromium fully exit

    @staticmethod
    async def _captcha_present(page) -> bool:
        try:
            for sel in ("iframe[src*='recaptcha']", "iframe[src*='hcaptcha']",
                        "iframe[src*='turnstile']", "div.g-recaptcha", ".h-captcha"):
                if await page.locator(sel).count() > 0:
                    return True
        except Exception:
            pass
        return False

    @staticmethod
    async def _click_submit(page) -> bool:
        selectors = [
            "button[type='submit']",
            "input[type='submit']",
            "button:has-text('Submit')",
            "button:has-text('Apply')",
            "button:has-text('Send')",
        ]
        for sel in selectors:
            try:
                btn = page.locator(sel).last
                if await btn.count() > 0 and await btn.is_visible():
                    await btn.click()
                    return True
            except Exception:
                continue
        return False
