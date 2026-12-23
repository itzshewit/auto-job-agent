"""Shared field-filling primitives used by all ATS handlers."""

from __future__ import annotations

import asyncio
import logging
import random

from playwright.async_api import Page

from ..form_analyzer import FormFieldInfo

log = logging.getLogger(__name__)

_SELECTOR_MAP = {
    "text": "input[type='text'], input:not([type])",
    "email": "input[type='email']",
    "tel": "input[type='tel']",
    "url": "input[type='url']",
    "textarea": "textarea",
    "file": "input[type='file']",
}


def _norm(s: str) -> str:
    return "".join(c for c in s.lower() if c.isalnum())


async def human_delay(min_s: float = 1.5, max_s: float = 4.0) -> None:
    await asyncio.sleep(random.uniform(min_s, max_s))


async def fill_text_field(page: Page, field: FormFieldInfo, value: str) -> bool:
    """Fill a text-like input/textarea by id/name/label association."""
    if not value:
        return False
    loc = await _locator_for(page, field)
    if loc is None:
        return False
    try:
        await loc.click()
        await loc.fill("")
        # type with slight randomness for realism
        await loc.press_sequentially(str(value), delay=random.randint(15, 45))
        return True
    except Exception as e:
        log.debug("fill failed for %s: %s", field.field_id, e)
        try:
            await loc.fill(str(value))
            return True
        except Exception:
            return False


async def _locator_for(page: Page, field: FormFieldInfo):
    """Build a Playwright locator for a field. Returns None if unresolvable."""
    # 1. by id — attribute selector, NOT "#id": Greenhouse field ids are
    # numeric ("4024732002") and "#4024732002" is an invalid CSS selector
    # that crashes querySelectorAll and sinks the whole application
    if field.field_id and not field.field_id.startswith(("grp_", "combo_", "field_")):
        fid = field.field_id.replace("\\", "\\\\").replace('"', '\\"')
        loc = page.locator(f'[id="{fid}"]')
        if await loc.count() > 0:
            return loc.first
    # 2. by name attribute
    if field.name:
        loc = page.locator(f"[name='{field.name}']")
        if await loc.count() > 0:
            return loc.first
    # 3. by label text
    if field.label:
        try:
            loc = page.get_by_label(field.label, exact=False)
            if await loc.count() > 0:
                return loc.first
        except Exception:
            pass
    return None


def _css_escape(s: str) -> str:
    return "".join(f"\\{c}" if not c.isalnum() and c != "-" and c != "_" else c for c in s)


async def select_option(page: Page, field: FormFieldInfo, value: str) -> bool:
    """Select an option in <select>, radio/checkbox group, or combobox."""
    if not value:
        return False
    loc = await _locator_for(page, field)

    # native select
    if field.field_type == "select":
        sel = loc or page.locator(f"select[name='{field.name}']") if field.name else None
        if sel is None:
            # find select whose label matches
            sel = page.locator("select")
            count = await sel.count()
            for i in range(count):
                s = sel.nth(i)
                try:
                    if _norm(field.label) in _norm(await s.evaluate("e => e.closest('div,fieldset,li')?.innerText || ''")):
                        sel = s
                        break
                except Exception:
                    continue
        try:
            await sel.select_option(label=value)
            return True
        except Exception:
            try:
                await sel.select_option(value=value)
                return True
            except Exception as e:
                log.debug("select_option failed %s: %s", field.field_id, e)
                return False

    # radio / checkbox groups: click the matching option label
    if field.field_type in ("radio", "checkbox"):
        group_name = field.field_id.removeprefix("grp_")
        # try matching option text
        for opt in field.options:
            if _norm(opt) == _norm(value) or _norm(value) in _norm(opt):
                try:
                    radio = page.locator(
                        f"input[type='{field.field_type}'][name='{group_name}']"
                    )
                    # click label containing option text
                    lbl = page.locator(f"label:has-text('{opt[:40]}')").first
                    await lbl.click()
                    return True
                except Exception:
                    continue
        # fallback: click input by value
        try:
            inp = page.locator(
                f"input[type='{field.field_type}'][name='{group_name}'][value='{value}']"
            ).first
            await inp.check()
            return True
        except Exception as e:
            log.debug("radio/checkbox select failed: %s", e)
            return False

    # ARIA combobox (React-Select style): click, type, pick option
    if field.field_type == "combobox":
        target = loc
        if target is None and field.name:
            target = page.locator(f"[role='combobox'][name='{field.name}'], [aria-haspopup='listbox'][name='{field.name}']")
        if target is None:
            target = page.locator("[role='combobox'], [aria-haspopup='listbox']").first
        try:
            await target.click()
            await asyncio.sleep(random.uniform(0.3, 0.8))
            await target.press_sequentially(str(value), delay=random.randint(30, 70))
            await asyncio.sleep(random.uniform(0.4, 1.0))
            # pick first matching option in listbox
            opt = page.locator(
                f"[role='option']:has-text('{value[:50]}'), li:has-text('{value[:50]}')"
            ).first
            await opt.click(timeout=3000)
            return True
        except Exception as e:
            log.debug("combobox select failed %s: %s", field.field_id, e)
            # try Enter fallback
            try:
                await target.press("Enter")
                return True
            except Exception:
                return False

    return False


async def upload_file(page: Page, field: FormFieldInfo, path: str) -> bool:
    loc = await _locator_for(page, field) or page.locator("input[type='file']").first
    try:
        await loc.set_input_files(path)
        return True
    except Exception as e:
        log.debug("file upload failed: %s", e)
        return False


async def fill_field(page: Page, field: FormFieldInfo, value: str, resume_path: str | None = None) -> bool:
    """Dispatch to the right filler by field type."""
    if field.field_type == "file":
        return await upload_file(page, field, resume_path or "") if resume_path else False
    if field.field_type in ("select", "radio", "checkbox", "combobox"):
        return await select_option(page, field, value)
    return await fill_text_field(page, field, value)
