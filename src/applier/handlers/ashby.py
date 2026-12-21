"""Ashby application form handler.

Ashby uses React-controlled inputs; after typing we dispatch input/change events
so React state registers before submit. Also handles its custom dropdowns.
"""

from __future__ import annotations

import logging

from playwright.async_api import Page

from ..form_analyzer import FormFieldInfo, extract_form_fields
from ._common import fill_field, human_delay
from .greenhouse import GreenhouseHandler

log = logging.getLogger(__name__)


class AshbyHandler(GreenhouseHandler):
    provider = "ashby"

    async def prepare(self, page: Page) -> None:
        # Ashby posting pages embed the application form or link to it
        try:
            btn = page.locator(
                "a:has-text('Apply'), button:has-text('Apply'), a[href*='/application'], a[href*='/apply']"
            ).first
            if await btn.count() > 0 and "/application" not in page.url and "/apply" not in page.url:
                await btn.click()
                await page.wait_for_load_state("domcontentloaded")
                await human_delay(1.0, 2.0)
        except Exception as e:
            log.debug("ashby prepare: %s", e)

    async def fill_form(
        self,
        page: Page,
        answers: dict[str, str],
        *,
        fields: list[FormFieldInfo] | None = None,
        resume_path: str | None = None,
    ) -> dict[str, bool]:
        if fields is None:
            fields = await extract_form_fields(page)
        results: dict[str, bool] = {}
        for f in fields:
            value = answers.get(f.field_id) or answers.get(f.label) or self._heuristic_answer(f, answers)
            if f.field_type == "file":
                results[f.field_id] = await fill_field(page, f, "", resume_path)
                continue
            if not value:
                continue
            ok = await fill_field(page, f, value)
            if ok and f.field_type in ("text", "email", "tel", "url", "textarea"):
                # ensure React picks up the value
                await self._dispatch_react_events(page, f)
            results[f.field_id] = ok
            await human_delay(0.8, 1.6)
        return results

    @staticmethod
    async def _dispatch_react_events(page: Page, f: FormFieldInfo) -> None:
        try:
            if f.field_id and not f.field_id.startswith(("grp_", "combo_", "field_")):
                loc = page.locator(f"#{f.field_id}")
            elif f.name:
                loc = page.locator(f"[name='{f.name}']")
            else:
                return
            await loc.evaluate(
                """el => {
                    el.dispatchEvent(new Event('input', {bubbles: true}));
                    el.dispatchEvent(new Event('change', {bubbles: true}));
                    el.dispatchEvent(new Event('blur', {bubbles: true}));
                }"""
            )
        except Exception:
            pass
