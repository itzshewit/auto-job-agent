"""Lever public postings JSON API scraper."""

from __future__ import annotations

import logging

from .base import BaseScraper, JobPosting

log = logging.getLogger(__name__)

API = "https://api.lever.co/v0/postings/{slug}?mode=json"


def _lever_ts(ms) -> str:
    """Lever createdAt is epoch milliseconds -> ISO string."""
    try:
        from datetime import datetime, timezone
        return datetime.fromtimestamp(int(ms) / 1000, tz=timezone.utc).isoformat()
    except Exception:
        return ""


class LeverScraper(BaseScraper):
    provider = "lever"

    async def fetch_board(self, slug: str) -> list[JobPosting]:
        slug = slug.strip().strip("/")
        try:
            data = await self.fetch_json(API.format(slug=slug))
        except Exception as e:
            log.warning("Lever board %s failed: %s", slug, e)
            return []
        if not isinstance(data, list):
            return []
        jobs = []
        for item in data:
            cats = item.get("categories") or {}
            hosted = item.get("hostedUrl") or item.get("applyUrl") or ""
            apply_url = item.get("applyUrl") or hosted
            jobs.append(
                JobPosting(
                    external_id=str(item.get("id", "")),
                    ats_provider=self.provider,
                    company=item.get("categories", {}).get("company", slug)
                    if isinstance(item.get("categories"), dict)
                    else slug,
                    title=item.get("text", ""),
                    location=cats.get("location", ""),
                    url=hosted,
                    apply_url=apply_url,
                    description_raw=item.get("descriptionPlain", "")
                    or item.get("description", ""),
                    tags=item.get("tags") or [],
                    posted_at=_lever_ts(item.get("createdAt")),
                )
            )
        log.info("Lever %s: %d jobs", slug, len(jobs))
        return jobs
