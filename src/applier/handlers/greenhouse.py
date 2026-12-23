"""Greenhouse application form handler.

Greenhouse boards render a standard form (often on boards.greenhouse.io/{slug}/jobs/{id}
or an embedded form). Handles text inputs, resume upload, selects, and the custom
React-Select demographic dropdowns via the shared combobox filler.
"""

from __future__ import annotations

import logging

from playwright.async_api import Page

from ..form_analyzer import FormFieldInfo, extract_form_fields
from ._common import fill_field, human_delay

log = logging.getLogger(__name__)


class GreenhouseHandler:
    provider = "greenhouse"

    async def prepare(self, page: Page) -> None:
        """Navigate to apply form if on job description page."""
        # Greenhouse job pages have an 'Apply' button/link to the form
        for sel in ("a[href*='greenhouse.io'][href*='/jobs/']", "button:has-text('Apply')", "a:has-text('Apply for this job')"):
            try:
                btn = page.locator(sel).first
                if await btn.count() > 0:
                    await btn.click()
                    await page.wait_for_load_state("domcontentloaded")
                    await human_delay(1.0, 2.0)
                    break
            except Exception:
                continue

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
            value = answers.get(f.field_id) or answers.get(f.label) or ""
            # heuristic fallback: map well-known labels even if LLM keyed differently
            if not value:
                value = self._heuristic_answer(f, answers)
            if f.field_type == "file":
                try:
                    results[f.field_id] = await fill_field(page, f, "", resume_path)
                except Exception as e:
                    log.debug("file fill failed %s: %s", f.field_id, e)
                    results[f.field_id] = False
            elif value:
                try:
                    results[f.field_id] = await fill_field(page, f, value)
                    await human_delay(0.8, 1.6)
                except Exception as e:
                    # one unfillable field must never sink the whole application
                    log.debug("field fill failed %s: %s", f.field_id, e)
                    results[f.field_id] = False
        return results

    @staticmethod
    def _heuristic_answer(f: FormFieldInfo, answers: dict[str, str]) -> str:
        label = (f.label or "").lower()
        for key, val in answers.items():
            if key.lower() in label or label in key.lower():
                return val
        return ""
