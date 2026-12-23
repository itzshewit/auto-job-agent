"""Enrich thin curated-list postings with real descriptions.

GitHub career-list READMEs only carry title/company/location/link. For rows
whose apply URL points at Greenhouse/Lever/Ashby we can fetch the employer's
own posting API to get the full description — giving the rule filter and the
LLM scorer real content to judge (remote policy, pay, conversion path,
sponsorship) instead of a synthesized stub.
"""

from __future__ import annotations

import asyncio
import logging
import re

import httpx

from .base import JobPosting, strip_html

log = logging.getLogger(__name__)

_GH_JOB = re.compile(r"greenhouse\.io/([^/?]+)/jobs/(\d+)", re.I)
_LEVER_JOB = re.compile(r"jobs\.lever\.co/([^/?]+)/([0-9a-f-]{36})", re.I)
_ASHBY_JOB = re.compile(r"jobs\.ashbyhq\.com/([^/?]+)/([0-9a-f-]{36})", re.I)

MAX_ENRICH = 400          # HTTP calls per harvest run
CONCURRENCY = 8
TIMEOUT = 15


async def _fetch(client: httpx.AsyncClient, url: str) -> dict | None:
    try:
        r = await client.get(url)
        if r.status_code == 200:
            return r.json()
    except Exception:
        return None
    return None


async def _greenhouse(client: httpx.AsyncClient, url: str) -> str:
    m = _GH_JOB.search(url)
    if not m:
        return ""
    board, job_id = m.group(1), m.group(2)
    data = await _fetch(client, f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs/{job_id}")
    if not data:
        return ""
    parts = [strip_html(data.get("content") or "")]
    loc = (data.get("location") or {}).get("name")
    if loc:
        parts.append(f"Location: {loc}")
    return "\n".join(p for p in parts if p)


async def _lever(client: httpx.AsyncClient, url: str) -> str:
    m = _LEVER_JOB.search(url)
    if not m:
        return ""
    company, job_id = m.group(1), m.group(2)
    data = await _fetch(client, f"https://api.lever.co/v0/postings/{company}/{job_id}")
    if not data:
        return ""
    parts = [strip_html(data.get("description") or "")]
    for lst in data.get("lists") or []:
        parts.append(strip_html(lst.get("text") or ""))
        for item in lst.get("content") or []:
            parts.append(strip_html(item))
    cats = data.get("categories") or {}
    if cats.get("location"):
        parts.append(f"Location: {cats['location']}")
    if cats.get("team"):
        parts.append(f"Team: {cats['team']}")
    wt = data.get("workplaceType")
    if wt:
        parts.append(f"Workplace type: {wt}")
    return "\n".join(p for p in parts if p)


async def _ashby(client: httpx.AsyncClient, url: str) -> str:
    m = _ASHBY_JOB.search(url)
    if not m:
        return ""
    org, job_id = m.group(1), m.group(2)
    data = await _fetch(
        client, f"https://api.ashbyhq.com/posting-api/job-board/{org}/{job_id}")
    if not data:
        return ""
    # posting API returns descriptionHtml / descriptionPlain-ish fields
    desc = (data.get("descriptionHtml") or data.get("description")
            or data.get("descriptionPlain") or "")
    parts = [strip_html(desc)]
    loc = data.get("location") or data.get("address", {}).get("postalAddress", {}).get("addressLocality")
    if isinstance(loc, dict):
        loc = loc.get("name") or ""
    if loc:
        parts.append(f"Location: {loc}")
    return "\n".join(p for p in parts if p)


# note: ashby per-job endpoint requires auth -> skipped; synthesized row
# context is used instead
_ENRICHERS = {
    "greenhouse": _greenhouse,
    "lever": _lever,
}


async def enrich_postings(postings: list[JobPosting]) -> int:
    """Fill description_raw for curated-list jobs on supported ATS boards.

    Returns number of postings successfully enriched.
    """
    targets = [
        p for p in postings
        if "github_career_list" in (p.tags or [])
        and p.ats_provider in _ENRICHERS
        and len(p.description_raw) < 600
    ][:MAX_ENRICH]
    if not targets:
        return 0

    sem = asyncio.Semaphore(CONCURRENCY)
    enriched = 0

    async with httpx.AsyncClient(
        timeout=TIMEOUT,
        headers={"User-Agent": "Mozilla/5.0 (compatible; job-agent/1.0)"},
        follow_redirects=True,
    ) as client:
        async def one(p: JobPosting) -> None:
            nonlocal enriched
            async with sem:
                fn = _ENRICHERS.get(p.ats_provider)
                if not fn:
                    return
                desc = await fn(client, p.apply_url)
                if desc and len(desc) > len(p.description_raw):
                    # keep the synthesized context line, append real description
                    p.description_raw = (p.description_raw + "\n\n" + desc)[:50000]
                    enriched += 1

        await asyncio.gather(*(one(p) for p in targets))
    log.info("enriched %d/%d curated-list postings", enriched, len(targets))
    return enriched
