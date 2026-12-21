"""Periodic DuckDuckGo dork search to auto-discover new ATS company slugs."""

from __future__ import annotations

import asyncio
import logging
import random
import re

from duckduckgo_search import DDGS

from config import load_search_targets
from database import Database

log = logging.getLogger(__name__)

GREENHOUSE_RE = re.compile(r"boards(?:-api)?\.greenhouse\.io/([A-Za-z0-9_-]+)", re.I)
LEVER_RE = re.compile(r"(?:jobs\.)?lever\.co/([A-Za-z0-9_-]+)", re.I)
ASHBY_RE = re.compile(r"jobs\.ashbyhq\.com/([A-Za-z0-9_-]+)", re.I)
SMARTRECRUITERS_RE = re.compile(r"jobs\.smartrecruiters\.com/([A-Za-z0-9_-]+)", re.I)
RECRUITEE_RE = re.compile(r"([A-Za-z0-9_-]+)\.recruitee\.com", re.I)
PERSONIO_RE = re.compile(r"([A-Za-z0-9_-]+)\.jobs\.personio\.de", re.I)

PROVIDER_PATTERNS = {
    "greenhouse": GREENHOUSE_RE,
    "lever": LEVER_RE,
    "ashby": ASHBY_RE,
    "smartrecruiters": SMARTRECRUITERS_RE,
    "recruitee": RECRUITEE_RE,
    "personio": PERSONIO_RE,
}

BAD_SLUGS = {
    "embed", "job", "jobs", "board", "boards", "api", "v1", "postings",
    "greenhouse", "lever", "ashbyhq", "www", "com", "apply", "careers",
    "en", "de", "fr", "es", "it", "nl", "pt", "pl", "tr", "br",
}


async def discover_new_slugs(db: Database | None = None) -> dict[str, list[str]]:
    """Run configured dork queries, extract ATS slugs, persist to ats_sources.

    Returns {provider: [new_slugs]}.
    """
    db = db or Database()
    await db.init()
    targets = load_search_targets()
    discovery = targets.get("discovery", {})
    if not discovery.get("enabled", True):
        return {}

    queries = discovery.get("queries", [])
    found: dict[str, set[str]] = {"greenhouse": set(), "lever": set(), "ashby": set()}

    def _search() -> None:
        with DDGS() as ddgs:
            for q in queries:
                try:
                    for r in ddgs.text(q, max_results=10):
                        href = r.get("href") or r.get("link") or ""
                        for provider, pattern in PROVIDER_PATTERNS.items():
                            for m in pattern.finditer(href):
                                slug = m.group(1).lower()
                                if slug and slug not in BAD_SLUGS and len(slug) > 1:
                                    found[provider].add(slug)
                except Exception as e:
                    log.warning("DDG query failed (%s): %s", q, e)
                time_sleep = random.uniform(1.5, 3.5)
                # rate-limit politely between queries
                import time

                time.sleep(time_sleep)

    await asyncio.to_thread(_search)

    new: dict[str, list[str]] = {}
    for provider, slugs in found.items():
        new[provider] = []
        existing = {s["company_slug"] for s in await db.active_sources(provider)}
        for slug in sorted(slugs):
            if slug not in existing:
                await db.add_source(provider, slug)
                new[provider].append(slug)
    log.info("Discovery found new slugs: %s", new)
    return new
