"""Dynamic resume tailorer: LLM restructures the candidate's REAL profile
facts around each job's extracted ATS keywords, then renders a clean
single-page PDF via headless Chromium (Playwright page.pdf)."""

from __future__ import annotations

import html
import logging
import re
from pathlib import Path

from pydantic import BaseModel, Field

from config import load_profile
from llm import get_llm_client
from scrapers.base import JobPosting

log = logging.getLogger(__name__)


class ResumeProject(BaseModel):
    name: str
    bullets: list[str] = Field(default_factory=list)


class TailoredResume(BaseModel):
    headline: str = ""
    summary: str = ""
    skills: list[str] = Field(default_factory=list)
    projects: list[ResumeProject] = Field(default_factory=list)


TAILOR_SYSTEM = """You are an expert technical resume writer. You rebuild ONE candidate's
resume for ONE specific job posting.

ABSOLUTE RULES:
- Use ONLY facts present in the CANDIDATE PROFILE. Never invent employers,
  degrees, dates, certifications, metrics, or tools that are not listed.
- Reorder/rename skills to mirror the job's extracted_ats_keywords EXACTLY
  where truthful (e.g. if the job says "PostgreSQL" and he knows SQL, you may
  write "SQL (PostgreSQL/MySQL)").
- Rewrite project bullets with strong action verbs and the job's terminology,
  but every claim must trace back to a real project in the profile.
- Select the 3-4 MOST relevant projects for this role — do not list all.
- summary: 2-3 sentences, early-career tone, mentions graduation 2027 and
  immediate remote availability when relevant.
- headline: one line, e.g. "Aspiring Backend Engineer | Python, Kotlin, Firebase".

Return ONLY valid JSON: {"headline": str, "summary": str,
"skills": [str], "projects": [{"name": str, "bullets": [str]}]}"""


def _safe_name(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]+", "_", text).strip("_")[:60] or "resume"


async def tailor_resume(
    job: JobPosting,
    *,
    keywords: list[str] | None = None,
    profile_text: str | None = None,
) -> TailoredResume | None:
    """LLM-generate a job-specific resume structure. None on failure."""
    llm = get_llm_client()
    if not llm.providers:
        return None
    profile = load_profile()
    ctx = profile_text or profile.to_prompt_context()
    kw = ", ".join(keywords or []) or "see posting"
    user = (
        f"CANDIDATE PROFILE:\n{ctx}\n\n"
        f"JOB: {job.title} at {job.company} ({job.location})\n"
        f"ATS KEYWORDS TO MIRROR: {kw}\n\n"
        f"JOB DESCRIPTION (excerpt):\n{(job.description_raw or '')[:6000]}\n\n"
        "Produce the tailored resume JSON now."
    )

    try:
        return await llm.generate_json(TAILOR_SYSTEM, user, TailoredResume)
    except Exception as e:
        log.warning("resume tailoring failed for %s: %s", job.url, e)
        return None


def render_resume_html(r: TailoredResume, profile=None) -> str:
    """Clean, single-column, ATS-parseable HTML (no tables for layout)."""
    profile = profile or load_profile()
    p = profile.personal
    esc = html.escape
    skills = " &bull; ".join(esc(s) for s in r.skills[:18])
    projects_html = ""
    for proj in r.projects[:4]:
        bullets = "".join(f"<li>{esc(b)}</li>" for b in proj.bullets[:4])
        projects_html += (
            f'<div class="proj"><div class="proj-name">{esc(proj.name)}</div>'
            f"<ul>{bullets}</ul></div>"
        )
    edu = profile.education
    edu_line = ""
    if edu.degree or edu.university:
        edu_line = (
            f'<div class="edu">{esc(edu.degree)} — {esc(edu.university)} '
            f'(expected {esc(edu.graduation_month)} {esc(edu.graduation_year)})</div>'
        )
    return f"""<!doctype html><html><head><meta charset="utf-8"><style>
@page {{ size: A4; margin: 14mm 16mm; }}
body {{ font-family: 'DejaVu Sans', Arial, sans-serif; font-size: 10.5pt;
       color: #111; line-height: 1.35; }}
h1 {{ font-size: 20pt; margin: 0 0 2px; }}
.contact {{ font-size: 9pt; color: #333; margin-bottom: 8px; }}
.headline {{ font-size: 11pt; font-weight: bold; color: #0b3d91; margin-bottom: 8px; }}
h2 {{ font-size: 11pt; text-transform: uppercase; letter-spacing: .06em;
     border-bottom: 1.5px solid #0b3d91; padding-bottom: 2px; margin: 12px 0 6px; }}
.summary {{ margin: 0 0 4px; }}
.skills {{ margin: 0; }}
.proj {{ margin-bottom: 7px; }}
.proj-name {{ font-weight: bold; }}
ul {{ margin: 2px 0 0 16px; padding: 0; }}
li {{ margin-bottom: 1px; }}
.edu {{ font-size: 10pt; margin-top: 4px; }}
</style></head><body>
<h1>{esc(p.full_name or (p.first_name + ' ' + p.last_name).strip())}</h1>
<div class="contact">{esc(p.city)}, {esc(p.country)} &nbsp;|&nbsp; {esc(p.email)}
 &nbsp;|&nbsp; {esc(p.phone)}<br>
{esc(p.linkedin_url)} &nbsp;|&nbsp; {esc(p.github_url)}
{(' &nbsp;|&nbsp; ' + esc(p.portfolio_url)) if p.portfolio_url else ''}</div>
<div class="headline">{esc(r.headline)}</div>
<h2>Summary</h2><p class="summary">{esc(r.summary)}</p>
<h2>Skills</h2><p class="skills">{skills}</p>
<h2>Projects</h2>{projects_html}
<h2>Education</h2>{edu_line}
</body></html>"""


async def generate_resume_pdf(
    job: JobPosting,
    out_dir: Path,
    *,
    keywords: list[str] | None = None,
) -> tuple[Path | None, dict | None]:
    """Tailor + render + print PDF. Returns (pdf_path, meta_dict)."""
    tailored = await tailor_resume(job, keywords=keywords)
    if tailored is None:
        return None, None
    html_doc = render_resume_html(tailored)
    out_dir.mkdir(parents=True, exist_ok=True)
    pdf_path = out_dir / f"{_safe_name(job.company)}_{_safe_name(job.title)}.pdf"
    try:
        from playwright.async_api import async_playwright
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=True)
            page = await browser.new_page()
            await page.set_content(html_doc, wait_until="load")
            await page.pdf(
                path=str(pdf_path), format="A4",
                print_background=False,
                margin={"top": "0", "bottom": "0", "left": "0", "right": "0"},
            )
            await browser.close()
    except Exception as e:
        log.warning("resume PDF render failed: %s", e)
        return None, None
    meta = {
        "headline": tailored.headline,
        "summary": tailored.summary,
        "skills": tailored.skills,
        "projects": [p.model_dump() for p in tailored.projects],
        "pdf": pdf_path.name,
    }
    return pdf_path, meta
