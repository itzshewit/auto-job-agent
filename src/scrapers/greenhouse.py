"""Greenhouse public board JSON API scraper."""

from __future__ import annotations

import logging

from .base import BaseScraper, JobPosting, strip_html

log = logging.getLogger(__name__)

API = "https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true"


class GreenhouseScraper(BaseScraper):
    provider = "greenhouse"

    async def fetch_board(self, slug: str) -> list[JobPosting]:
        slug = slug.strip().strip("/")
        try:
            data = await self.fetch_json(API.format(slug=slug))
        except Exception as e:
            log.warning("Greenhouse board %s failed: %s", slug, e)
            return []
        jobs = []
        for item in data.get("jobs", []):
            content = item.get("content", "")
            jobs.append(
                JobPosting(
                    external_id=str(item.get("id", "")),
                    ats_provider=self.provider,
                    company=item.get("company_name") or slug,
                    title=item.get("title", ""),
                    location=(item.get("location") or {}).get("name", ""),
                    url=item.get("absolute_url", ""),
                    apply_url=item.get("absolute_url", ""),
                    description_raw=strip_html(content) or content,
                    posted_at=item.get("updated_at") or "",
                )
            )
        log.info("Greenhouse %s: %d jobs", slug, len(jobs))
        return jobs
