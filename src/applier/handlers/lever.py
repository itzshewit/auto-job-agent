"""Lever application form handler.

Lever hosted apply pages (jobs.lever.co/{slug}/{id}/apply) have standard inputs
plus custom questions under cards[...] and urls[LinkedIn] style names.
"""

from __future__ import annotations

import logging

from playwright.async_api import Page

from ..form_analyzer import FormFieldInfo, extract_form_fields
from ._common import fill_field, human_delay
from .greenhouse import GreenhouseHandler  # reuse heuristics

log = logging.getLogger(__name__)


class LeverHandler(GreenhouseHandler):
    provider = "lever"

    async def prepare(self, page: Page) -> None:
        # If on posting page, click through to /apply
        if "/apply" not in page.url:
            try:
                btn = page.locator("a.apply-button, a[href$='/apply'], button:has-text('Apply')").first
                if await btn.count() > 0:
                    await btn.click()
                    await page.wait_for_load_state("domcontentloaded")
                    await human_delay(1.0, 2.0)
            except Exception as e:
                log.debug("lever prepare: %s", e)

    async def fill_form(
        self,
        page: Page,
        answers: dict[str, str],
        *,
        fields: list[FormFieldInfo] | None = None,
        resume_path: str | None = None,
    ) -> dict[str, bool]:
        return await super().fill_form(
            page, answers, fields=fields, resume_path=resume_path
        )
