"""Ashby public job board API scraper.

Uses https://api.ashbyhq.com/posting-api/job-board/{slug} which returns JSON.
Falls back to parsing the embedded __appData JSON from the hosted board page.
"""

from __future__ import annotations

import json
import logging
import re

from .base import BaseScraper, JobPosting, strip_html

log = logging.getLogger(__name__)

API = "https://api.ashbyhq.com/posting-api/job-board/{slug}"
BOARD_PAGE = "https://jobs.ashbyhq.com/{slug}"


class AshbyScraper(BaseScraper):
    provider = "ashby"

    async def fetch_board(self, slug: str) -> list[JobPosting]:
        slug = slug.strip().strip("/")
        try:
            data = await self.fetch_json(API.format(slug=slug))
        except Exception as e:
            log.warning("Ashby API %s failed (%s); trying page fallback", slug, e)
            return await self._fetch_via_page(slug)
        jobs_raw = data.get("jobs") or []
        jobs = []
        for item in jobs_raw:
            loc = item.get("location") or ""
            if isinstance(loc, dict):
                loc = loc.get("name", "")
            apply_url = (
                f"https://jobs.ashbyhq.com/{slug}/{item.get('id', '')}"
                if item.get("id")
                else BOARD_PAGE.format(slug=slug)
            )
            jobs.append(
                JobPosting(
                    external_id=str(item.get("id", "")),
                    ats_provider=self.provider,
                    company=data.get("organization", {}).get("name", slug)
                    if isinstance(data.get("organization"), dict)
                    else slug,
                    title=item.get("title", ""),
                    location=loc or "Remote",
                    url=apply_url,
                    apply_url=apply_url,
                    description_raw=strip_html(item.get("descriptionHtml", ""))
                    or strip_html(item.get("descriptionPlain", "")),
                    posted_at=item.get("publishedAt") or "",
                )
            )
        log.info("Ashby %s: %d jobs", slug, len(jobs))
        return jobs

    async def _fetch_via_page(self, slug: str) -> list[JobPosting]:
        try:
            html = await self.fetch_text(BOARD_PAGE.format(slug=slug))
        except Exception as e:
            log.warning("Ashby page %s failed: %s", slug, e)
            return []
        m = re.search(r'<script id="__appData" type="application/json">(.*?)</script>', html, re.S)
        if not m:
            return []
        try:
            app_data = json.loads(m.group(1))
        except json.JSONDecodeError:
            return []
        # Ashby embeds posting list under various keys; search recursively.
        jobs_raw = self._find_jobs(app_data)
        jobs = []
        for item in jobs_raw:
            if not isinstance(item, dict) or "title" not in item:
                continue
            jid = str(item.get("id") or item.get("jobId") or item.get("uuid") or "")
            apply_url = f"https://jobs.ashbyhq.com/{slug}/{jid}" if jid else BOARD_PAGE.format(slug=slug)
            jobs.append(
                JobPosting(
                    external_id=jid,
                    ats_provider=self.provider,
                    company=slug,
                    title=item.get("title", ""),
                    location=item.get("location", "") or "Remote",
                    url=apply_url,
                    apply_url=apply_url,
                    description_raw=strip_html(item.get("descriptionHtml", "")),
                )
            )
        log.info("Ashby %s (page): %d jobs", slug, len(jobs))
        return jobs

    @staticmethod
    def _find_jobs(node: object) -> list[dict]:
        if isinstance(node, dict):
            for key in ("jobs", "jobPostings", "postings", "results"):
                v = node.get(key)
                if isinstance(v, list) and v and isinstance(v[0], dict) and "title" in v[0]:
                    return v
            for v in node.values():
                found = AshbyScraper._find_jobs(v)
                if found:
                    return found
        elif isinstance(node, list):
            for v in node:
                found = AshbyScraper._find_jobs(v)
                if found:
                    return found
        return []
