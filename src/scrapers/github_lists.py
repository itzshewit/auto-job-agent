"""GitHub-hosted curated career lists (SimplifyJobs internships / new-grad
positions and similar community-maintained READMEs).

These READMEs embed jobs as HTML <tr>/<td> rows or markdown tables. Each row
carries company, role, location and a direct employer apply link — often to
Greenhouse/Lever/Ashby, which our auto-apply engine supports.

Because rows have no full description, we synthesize an honest description
from the row fields + list category so downstream filters/scoring still work.
Postings are tagged "github_career_list" so the rule filter can relax its
minimum-description requirement for this source only.
"""

from __future__ import annotations

import hashlib
import logging
import re
from urllib.parse import urlparse, urlunparse, parse_qsl, urlencode

from .base import BaseScraper, JobPosting, strip_html
from .rss_boards import detect_ats

log = logging.getLogger(__name__)

_TAG = re.compile(r"<[^>]+>")
_HREF = re.compile(r'href="([^"]+)"', re.I)
_CELL = re.compile(r"<td[^>]*>(.*?)</td>", re.S | re.I)
_SKIP_LINK_DOMAINS = ("simplify.jobs", "github.com", "imgur.com", "shields.io",
                      "discord", "linkedin.com/company")
_BRANCHES = ("dev", "main", "master")


def _cell_text(html: str) -> str:
    return re.sub(r"\s+", " ", strip_html(html)).strip()


def _clean_url(url: str) -> str:
    """Strip tracking params, keep the canonical apply URL."""
    try:
        p = urlparse(url)
        q = [(k, v) for k, v in parse_qsl(p.query) if not k.lower().startswith(("utm_", "ref"))]
        return urlunparse((p.scheme, p.netloc, p.path, "", urlencode(q), ""))
    except Exception:
        return url


def _pick_apply_url(cell_html: str) -> str:
    """First external job link in the apply cell (skip company/profile links)."""
    for href in _HREF.findall(cell_html):
        href = href.strip()
        if not href.startswith("http"):
            continue
        host = urlparse(href).netloc.lower()
        if any(d in host for d in _SKIP_LINK_DOMAINS):
            continue
        # prefer links that look like real job postings
        return _clean_url(href)
    return ""


def _parse_row(row_html: str) -> tuple[list[str], list[str]] | None:
    cells = _CELL.findall(row_html)
    if len(cells) < 3:
        return None
    texts = [_cell_text(c) for c in cells]
    links = [_HREF.findall(c) for c in cells]
    return texts, [h for sub in links for h in sub]


class GitHubListsScraper(BaseScraper):
    """Fetches configured GitHub repos' README career lists."""

    provider = "github_list"

    def __init__(self, repos: list[dict], **kwargs):
        super().__init__(**kwargs)
        self.repos = repos  # [{"repo": "owner/name", "branch": "dev"|None, "kind": "internship"|"new_grad"}]

    async def fetch_board(self, slug: str) -> list[JobPosting]:  # pragma: no cover
        return []

    async def fetch_feed(self) -> list[JobPosting]:
        jobs: list[JobPosting] = []
        for cfg in self.repos:
            repo = cfg.get("repo", "")
            kind = cfg.get("kind", "career_list")
            if not repo or "/" not in repo:
                continue
            try:
                jobs.extend(await self._fetch_repo(repo, kind, cfg.get("branch")))
            except Exception as e:
                log.warning("github list %s failed: %s", repo, e)
        log.info("GitHub career lists: %d postings", len(jobs))
        return jobs

    async def _fetch_repo(self, repo: str, kind: str, branch: str | None) -> list[JobPosting]:
        text = ""
        branches = [branch] if branch else _BRANCHES
        for br in branches:
            try:
                text = await self.fetch_text(
                    f"https://raw.githubusercontent.com/{repo}/{br}/README.md")
                break
            except Exception:
                continue
        if not text:
            return []

        jobs: list[JobPosting] = []
        section = ""
        buf = ""
        last_company = ""

        def flush() -> None:
            nonlocal buf, last_company
            row = _last_row(buf)
            buf = ""
            if "<td" not in row:
                return
            parsed = _parse_row(row)
            if not parsed:
                return
            texts, _links = parsed
            company = re.sub(r"^[^\w]+", "", texts[0]).strip()
            if company in ("", "↳", "-"):
                company = last_company
            elif company.lower() != "company":
                last_company = company
            title = texts[1] if len(texts) > 1 else ""
            location = texts[2] if len(texts) > 2 else ""
            cells_html = re.findall(r"<td[^>]*>.*?</td>", row, re.S | re.I)
            apply_cell = cells_html[3] if len(cells_html) > 3 else ""
            apply_url = _pick_apply_url(apply_cell)
            if not apply_url or not title or title.lower() in ("role",):
                return
            url = apply_url
            desc = (
                f"{kind.replace('_', '-')} role: {title} at {company}. "
                f"Location: {location or 'not specified'}. "
                f"Category: {section or 'general'}. "
                f"Source: curated career list {repo} (updated daily by the community). "
                f"Apply directly via the employer's ATS portal ({detect_ats(apply_url)})."
            )
            jobs.append(JobPosting(
                external_id=hashlib.sha1(url.encode()).hexdigest()[:16],
                ats_provider=detect_ats(apply_url),
                company=re.sub(r"^[^\w]+", "", company)[:120],
                title=re.sub(r"^[^\w]+", "", strip_html(title))[:200],
                location=strip_html(location)[:120] or "Unknown",
                url=url,
                apply_url=apply_url,
                description_raw=desc,
                tags=["github_career_list", kind],
            ))

        for line in text.splitlines():
            h = re.match(r"^##\s+(.+)", line)
            if h:
                section = strip_html(h.group(1))[:80]
            if "<tr" in line:
                buf += line + "\n"
            elif buf:
                buf += line + "\n"
                if "</tr>" in line:
                    flush()
        return jobs


def _last_row(buf: str) -> str:
    """Return only the last complete <tr> block inside buf."""
    start = buf.rfind("<tr")
    end = buf.rfind("</tr>")
    if start == -1 or end == -1 or end < start:
        return buf
    return buf[start:end + 5]
