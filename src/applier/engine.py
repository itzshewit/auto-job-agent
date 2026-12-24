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


def default_answers(fields: list) -> dict[str, str]:
    """Deterministic fallback form filler when no LLM key is configured."""
    p = load_profile()
    comp = p.compliance
    out: dict[str, str] = {}
    for f in fields:
        label = (f.label or "").lower()
        fid = f.field_id
        val = ""
        if any(k in label for k in ("first name", "given name")):
            val = p.personal.first_name
        elif any(k in label for k in ("last name", "family name", "surname")):
            val = p.personal.last_name
        elif "full name" in label or label.strip() == "name":
            val = p.personal.full_name
        elif "email" in label:
            val = p.personal.email
        elif "phone" in label or "mobile" in label:
            val = p.personal.phone
        elif "linkedin" in label:
            val = p.personal.linkedin_url
        elif "github" in label:
            val = p.personal.github_url
        elif "portfolio" in label or "website" in label:
            val = p.personal.portfolio_url or p.personal.linkedin_url
        elif "location" in label or "city" in label:
            val = f"{p.personal.city}, {p.personal.country}"
        elif "country" in label:
            val = p.personal.country
        elif "resume" in label or "cv" in label:
            continue  # file inputs handled via resume_path
        elif "authorized" in label or "authorised" in label or "work permit" in label or "eligible to work" in label:
            val = "no" if not comp.legally_authorized_us else "yes"
        elif "sponsor" in label or "visa" in label:
            val = "yes" if comp.requires_visa_sponsorship else "no"
        elif "gender" in label:
            val = comp.gender
        elif "race" in label or "ethnicity" in label:
            val = comp.race_ethnicity
        elif "veteran" in label:
            val = comp.veteran_status
        elif "disability" in label or "disabilit" in label:
            val = comp.disability_status
        elif "salary" in label or "compensation" in label or "pay" in label:
            val = p.preferences.desired_salary_usd
        elif f.field_type == "file":
            continue
        elif f.field_type == "select" and f.options:
            val = _match_option(f.options, label, p)
        elif f.field_type in ("radio", "checkbox") and f.options:
            val = _match_option(f.options, label, p)
        if val:
            out[fid] = str(val)
    return out


def _match_option(options: list[str], label: str, p) -> str:
    low = [o.lower() for o in options]
    if "decline" in label or "self-identify" in label or "self identify" in label:
        for o in options:
            if "decline" in o.lower():
                return o
    if "authorized" in label or "eligible" in label or "permit" in label:
        want = "yes" if p.compliance.legally_authorized_us else "no"
        for o, l in zip(options, low):
            if l.strip() in (want, want + ".") or l.startswith(want):
                return o
    if "sponsor" in label or "visa" in label:
        want = "yes" if p.compliance.requires_visa_sponsorship else "no"
        for o, l in zip(options, low):
            if l.strip().startswith(want):
                return o
    if "country" in label:
        for o, l in zip(options, low):
            if p.personal.country.lower() in l:
                return o
    # An arbitrary first option can be a legal declaration. Leave unknown
    # choices unanswered so the application is routed for human review.
    return ""


def unanswered_required_fields(fields: list, answers: dict[str, str], resume_path: str) -> list[str]:
    """Return required fields that cannot safely be answered from the profile.

    This is intentionally conservative: an automation must never guess at a
    legal attestation, salary commitment, or bespoke factual question.
    """
    missing: list[str] = []
    for field in fields:
        if not field.required:
            continue
        if field.field_type == "file":
            if not resume_path or not Path(resume_path).is_file():
                missing.append(field.label or field.field_id)
            continue
        supplied = str(answers.get(field.field_id, "")).strip()
        # A browser gives native selects/radios a value even when the candidate
        # has made no choice (usually the first option). Treating that default
        # as an answer could silently accept a legal attestation or other
        # commitment, so these controls always require an explicit answer.
        defaultable_control = field.field_type in {"select", "radio", "checkbox", "combobox"}
        if not supplied and (defaultable_control or not field.current_value):
            missing.append(field.label or field.field_id)
    return missing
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

    async def draft_answers(self, job: JobPosting, fields: list, research: str = "") -> dict[str, str]:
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
        context = (
            f"Applying to {job.company} — {job.title} ({job.location})\n\n"
            f"COMPANY/ROLE RESEARCH gathered from the live application page:\n{research[:3500]}"
        )
        if not get_llm_client().providers:
            return default_answers(llm_fields)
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
        resume_path: str | None = None,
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

            # research the company/role from the live page before drafting
            research = await self._extract_page_context(page)

            if answers is None:
                answers = await self.draft_answers(job, fields_to_llm_schema(fields), research)

            unresolved = unanswered_required_fields(
                fields, answers, resume_path or self.resume_path
            )
            if unresolved:
                shot = screenshot_path or (
                    self.settings.screenshots_path / "manual_review"
                    / f"{job.external_id or 'job'}.png"
                )
                shot.parent.mkdir(parents=True, exist_ok=True)
                await page.screenshot(path=str(shot), full_page=True)
                return ApplyResult(
                    success=False, status="MANUAL_ONLY", screenshot_path=str(shot),
                    answers=answers,
                    error="Required information needs candidate confirmation: " + "; ".join(unresolved[:5]),
                )

            # research-informed cover letter (only when LLM available & not supplied)
            if get_llm_client().providers and not answers.get("tailored_cover_letter"):
                try:
                    answers["tailored_cover_letter"] = await get_llm_client().cover_letter(
                        company=job.company, title=job.title,
                        company_context=research, job_context=job.description_raw[:3000],
                    )
                except Exception as e:
                    log.warning("cover letter generation failed: %s", e)

            fill_results = await handler.fill_form(
                page, answers, fields=fields,
                resume_path=resume_path or self.resume_path,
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
                # verify outcome: visible validation errors => not submitted
                try:
                    errs = page.locator(
                        "[role='alert'], .error, .field-error, "
                        "[class*='error-message'], [class*='has-error']"
                    )
                    visible_errs = 0
                    for i in range(min(await errs.count(), 15)):
                        try:
                            if await errs.nth(i).is_visible():
                                visible_errs += 1
                        except Exception:
                            break
                    if visible_errs:
                        return ApplyResult(
                            success=False, status="FAILED",
                            screenshot_path=str(shot), answers=answers,
                            error=f"form validation errors after submit ({visible_errs} visible)",
                        )
                except Exception:
                    pass
                if not await self._submission_confirmed(page):
                    # Clicking a button is not evidence that an employer
                    # received the application. Do not retry (which could
                    # duplicate an application); retain the screenshot and
                    # ask for a one-time human confirmation instead.
                    return ApplyResult(
                        success=False, status="MANUAL_ONLY",
                        screenshot_path=str(shot), answers=answers,
                        error="Submit was clicked but no success confirmation could be verified",
                    )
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
    async def _extract_page_context(page) -> str:
        """Grab title/meta/visible text from the application page for research."""
        try:
            return await page.evaluate(
                """() => {
                    const meta = n => (document.querySelector(`meta[name="${n}"],meta[property="${n}"]`)||{}).content || '';
                    const text = (document.body && document.body.innerText || '').replace(/\\s+/g,' ').slice(0, 4500);
                    return [document.title, meta('description'), meta('og:description'), text].filter(Boolean).join('\\n\\n');
                }"""
            )
        except Exception:
            return ""

    @staticmethod
    async def _captcha_present(page) -> bool:
        """True only for a VISIBLE challenge widget. Greenhouse embeds an
        invisible reCAPTCHA badge (bframe iframe, bottom-right corner) on
        every form — treating that as a captcha would block ALL submits."""
        try:
            return bool(await page.evaluate("""() => {
              const sels = "iframe[src*='recaptcha'], iframe[src*='hcaptcha'], " +
                "iframe[src*='turnstile'], .g-recaptcha iframe, .h-captcha iframe";
              for (const el of document.querySelectorAll(sels)) {
                // invisible-reCAPTCHA badge floats bottom-right, fixed pos
                if (el.closest('.grecaptcha-badge')) continue;
                const r = el.getBoundingClientRect();
                const cs = getComputedStyle(el);
                if (r.width > 100 && r.height > 40 &&
                    cs.position !== 'fixed' && cs.display !== 'none' &&
                    cs.visibility !== 'hidden') return true;
              }
              return false;
            }"""))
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

    @staticmethod
    async def _submission_confirmed(page) -> bool:
        """Look for an affirmative post-submit receipt, never infer success."""
        try:
            text = await page.locator("body").inner_text(timeout=5000)
            if re.search(
                r"\b(application|application\s+has\s+been|form)\s+"
                r"(was\s+)?(submitted|received|complete)|"
                r"\bthank\s+you\s+for\s+(applying|your\s+application)|"
                r"\bwe\s+have\s+received\s+your\s+application",
                text,
                re.I,
            ):
                return True
            # Some ATS forms replace the page URL with a confirmation route.
            return bool(re.search(r"(confirmation|thank[-_]?you|application[-_]?complete)", page.url, re.I))
        except Exception:
            return False
