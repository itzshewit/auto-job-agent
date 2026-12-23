"""Remote job board scrapers: Remotive (JSON API), WeWorkRemotely (RSS),
Himalayas (JSON API). Detects ATS provider of external apply links."""

from __future__ import annotations

import logging
import re
from urllib.parse import urlparse

import feedparser
import httpx

from .base import BaseScraper, JobPosting, strip_html

log = logging.getLogger(__name__)

REMOTE_KEYWORDS = re.compile(
    r"\b(remote|anywhere|worldwide|global|distributed|wfh|work from home)\b", re.I
)


def detect_ats(url: str) -> str:
    """Classify an apply URL by ATS provider."""
    u = url.lower()
    if "greenhouse.io" in u or "boards.greenhouse" in u:
        return "greenhouse"
    if "lever.co" in u or "jobs.lever" in u:
        return "lever"
    if "ashbyhq.com" in u:
        return "ashby"
    if "smartrecruiters.com" in u:
        return "smartrecruiters"
    if "recruitee.com" in u:
        return "recruitee"
    if "personio" in u:
        return "personio"
    if "workable.com" in u:
        return "workable"
    if "myworkdayjobs.com" in u or "workday" in u:
        return "workday"
    if "icims.com" in u:
        return "icims"
    if "taleo.net" in u:
        return "taleo"
    return "rss"


def is_remote_friendly(text: str) -> bool:
    return bool(REMOTE_KEYWORDS.search(text or ""))


class RemotiveScraper(BaseScraper):
    provider = "rss"
    API = "https://remotive.com/api/remote-jobs?category=software-dev&limit=200"

    async def fetch_feed(self) -> list[JobPosting]:
        try:
            data = await self.fetch_json(self.API)
        except Exception as e:
            log.warning("Remotive fetch failed: %s", e)
            return []
        jobs = []
        for item in data.get("jobs", []):
            apply_url = item.get("url", "")
            desc = item.get("description", "")
            jobs.append(
                JobPosting(
                    external_id=str(item.get("id", "")),
                    ats_provider=detect_ats(apply_url),
                    company=item.get("company_name", ""),
                    title=item.get("title", ""),
                    location=item.get("candidate_required_location", "Worldwide") or "Remote",
                    url=apply_url,
                    apply_url=apply_url,
                    description_raw=strip_html(desc),
                    tags=item.get("tags") or [],
                )
            )
        log.info("Remotive: %d jobs", len(jobs))
        return jobs

    async def fetch_board(self, slug: str) -> list[JobPosting]:  # pragma: no cover
        return await self.fetch_feed()


class WeWorkRemotelyScraper(BaseScraper):
    provider = "rss"
    FEED = "https://weworkremotely.com/categories/remote-programming-jobs.rss"

    async def fetch_feed(self) -> list[JobPosting]:
        try:
            raw = await self.fetch_text(self.FEED)
        except Exception as e:
            log.warning("WWR fetch failed: %s", e)
            return []
        feed = feedparser.parse(raw)
        jobs = []
        for entry in feed.entries:
            link = getattr(entry, "link", "") or ""
            # WWR links go through their redirect; region tag is in categories/tags
            region = ""
            for tag in getattr(entry, "tags", []) or []:
                region = tag.get("term", "")
                if region:
                    break
            desc = getattr(entry, "summary", "") or getattr(entry, "description", "")
            jobs.append(
                JobPosting(
                    external_id=getattr(entry, "id", link),
                    ats_provider=detect_ats(link),
                    company=getattr(entry, "author", "") or self._company_from_title(entry),
                    title=getattr(entry, "title", ""),
                    location=region or "Remote",
                    url=link,
                    apply_url=link,
                    description_raw=strip_html(desc),
                )
            )
        log.info("WeWorkRemotely: %d jobs", len(jobs))
        return jobs

    @staticmethod
    def _company_from_title(entry: object) -> str:
        title = getattr(entry, "title", "") or ""
        # WWR titles look like "Company: Role"
        if ":" in title:
            return title.split(":", 1)[0].strip()
        return ""

    async def fetch_board(self, slug: str) -> list[JobPosting]:  # pragma: no cover
        return await self.fetch_feed()


class HimalayasScraper(BaseScraper):
    provider = "rss"
    API = "https://himalayas.app/jobs/api?limit=100"

    async def fetch_feed(self) -> list[JobPosting]:
        try:
            data = await self.fetch_json(self.API)
        except Exception as e:
            log.warning("Himalayas fetch failed: %s", e)
            return []
        items = data.get("jobs") or data.get("data") or data if isinstance(data, list) else data.get("jobs", [])
        if isinstance(data, dict):
            items = data.get("jobs") or data.get("data") or []
        jobs = []
        for item in items or []:
            if not isinstance(item, dict):
                continue
            apply_url = item.get("application_url") or item.get("url") or item.get("job_url", "")
            company = item.get("company_name") or (item.get("company") or {}).get("name", "")
            jobs.append(
                JobPosting(
                    external_id=str(item.get("id") or item.get("job_id") or apply_url),
                    ats_provider=detect_ats(apply_url),
                    company=company,
                    title=item.get("title") or item.get("position", ""),
                    location=item.get("location") or item.get("candidate_location", "Remote"),
                    url=apply_url,
                    apply_url=apply_url,
                    description_raw=strip_html(item.get("description") or item.get("description_html", "")),
                )
            )
        log.info("Himalayas: %d jobs", len(jobs))
        return jobs

    async def fetch_board(self, slug: str) -> list[JobPosting]:  # pragma: no cover
        return await self.fetch_feed()
