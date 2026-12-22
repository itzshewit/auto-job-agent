"""Workable connector — public jobs widget API (no key required).

GET account info + POST job search per company subdomain.
Apply links resolve to https://apply.workable.com/{subdomain}/j/{shortcode}/
which is a JS portal -> detected as MANUAL_ONLY downstream (no auto-apply
handler yet), but jobs still flow through scoring for the dashboard.
"""

from __future__ import annotations

import logging

from .base import BaseScraper, JobPosting, strip_html
from .rss_boards import detect_ats

log = logging.getLogger(__name__)


class WorkableScraper(BaseScraper):
    provider = "workable"

    async def fetch_board(self, slug: str) -> list[JobPosting]:
        slug = slug.strip().strip("/")
        try:
            r = await self._client.post(
                f"https://apply.workable.com/api/v3/accounts/{slug}/jobs",
                json={
                    "query": "", "location": [], "department": [],
                    "worktype": [], "remote": [],
                },
            )
            if r.status_code != 200:
                log.warning("Workable %s HTTP %s", slug, r.status_code)
                return []
            data = r.json()
        except Exception as e:
            log.warning("Workable %s failed: %s", slug, e)
            return []

        results = data.get("results") or data.get("jobs") or []
        jobs = []
        for item in results:
            if not isinstance(item, dict):
                continue
            shortcode = item.get("shortcode") or item.get("id") or ""
            if not shortcode:
                continue
            apply_url = (
                item.get("url")
                or f"https://apply.workable.com/{slug}/j/{shortcode}/"
            )
            loc = item.get("location") or {}
            loc_name = loc.get("city") or loc.get("country") or "Remote"
            if isinstance(loc_name, dict):
                loc_name = loc_name.get("name", "Remote")
            jobs.append(JobPosting(
                external_id=str(shortcode),
                ats_provider=detect_ats(apply_url),
                company=slug,
                title=item.get("title", ""),
                location=str(loc_name)[:120] or "Remote",
                url=apply_url, apply_url=apply_url,
                description_raw=strip_html(
                    item.get("description") or item.get("snippet") or ""
                ),
            ))
        log.info("Workable %s: %d jobs", slug, len(jobs))
        return jobs
