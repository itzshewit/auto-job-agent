"""Additional free no-key job sources:

- Jobicy API (remote jobs JSON)
- Working Nomads API (remote jobs JSON)
- RemoteOK unofficial JSON API
- SmartRecruiters public postings API (needs company slug)
- Recruitee public offers API (needs company slug)
- Personio job board XML (needs company slug)
"""

from __future__ import annotations

import logging
import xml.etree.ElementTree as ET

from .base import BaseScraper, JobPosting, strip_html

log = logging.getLogger(__name__)


class JobicyScraper(BaseScraper):
    provider = "rss"
    API = "https://jobicy.com/api/v2/remote-jobs?count=100&geo=worldwide"

    async def fetch_feed(self) -> list[JobPosting]:
        try:
            data = await self.fetch_json(self.API)
        except Exception as e:
            log.warning("Jobicy fetch failed: %s", e)
            return []
        jobs = []
        for item in data.get("jobs", []) if isinstance(data, dict) else data:
            if not isinstance(item, dict):
                continue
            url = item.get("url", "")
            jobs.append(JobPosting(
                external_id=str(item.get("id", url)),
                ats_provider="rss",
                company=item.get("companyName", ""),
                title=item.get("jobTitle", ""),
                location=item.get("jobGeo") or "Worldwide",
                url=url, apply_url=url,
                description_raw=strip_html(item.get("jobDescription", "")),
            ))
        log.info("Jobicy: %d jobs", len(jobs))
        return jobs

    async def fetch_board(self, slug: str):
        return await self.fetch_feed()


class WorkingNomadsScraper(BaseScraper):
    provider = "rss"
    API = "https://www.workingnomads.com/api/exposed_jobs/"

    async def fetch_feed(self) -> list[JobPosting]:
        try:
            data = await self.fetch_json(self.API)
        except Exception as e:
            log.warning("WorkingNomads fetch failed: %s", e)
            return []
        jobs = []
        for item in data if isinstance(data, list) else []:
            url = item.get("url", "")
            jobs.append(JobPosting(
                external_id=str(item.get("id", url)),
                ats_provider="rss",
                company=item.get("company_name", ""),
                title=item.get("title", ""),
                location=item.get("location") or "Remote",
                url=url, apply_url=url,
                description_raw=strip_html(item.get("description", "")),
                tags=item.get("tags") or [],
            ))
        log.info("WorkingNomads: %d jobs", len(jobs))
        return jobs

    async def fetch_board(self, slug: str):
        return await self.fetch_feed()


class RemoteOKScraper(BaseScraper):
    provider = "rss"
    API = "https://remoteok.com/api"

    async def fetch_feed(self) -> list[JobPosting]:
        try:
            data = await self.fetch_json(self.API)
        except Exception as e:
            log.warning("RemoteOK fetch failed: %s", e)
            return []
        jobs = []
        # first element is a legal/notice object
        for item in data[1:] if isinstance(data, list) else []:
            if not isinstance(item, dict) or item.get("position") is None:
                continue
            url = item.get("url", "")
            apply_url = item.get("apply_url") or url
            loc = item.get("location") or ""
            if isinstance(loc, str) and "Worldwide" in loc:
                loc = "Worldwide"
            jobs.append(JobPosting(
                external_id=str(item.get("id", url)),
                ats_provider="rss",
                company=item.get("company", ""),
                title=item.get("position", ""),
                location=loc or "Remote",
                url=url, apply_url=apply_url,
                description_raw=strip_html(
                    (item.get("description") or "") + " " + (item.get("tags") and " ".join(map(str, item["tags"])) or "")
                ),
                tags=item.get("tags") or [],
            ))
        log.info("RemoteOK: %d jobs", len(jobs))
        return jobs

    async def fetch_board(self, slug: str):
        return await self.fetch_feed()


class SmartRecruitersScraper(BaseScraper):
    provider = "smartrecruiters"
    API = "https://api.smartrecruiters.com/v1/companies/{slug}/postings?limit=100&offset=0"

    async def fetch_board(self, slug: str) -> list[JobPosting]:
        slug = slug.strip().strip("/")
        try:
            data = await self.fetch_json(self.API.format(slug=slug))
        except Exception as e:
            log.warning("SmartRecruiters %s failed: %s", slug, e)
            return []
        jobs = []
        for item in data.get("content", []):
            jid = item.get("id", "")
            apply_url = f"https://jobs.smartrecruiters.com/{slug}/{jid}"
            loc = item.get("location") or {}
            loc_name = loc.get("city") or loc.get("region") or "Remote"
            jobs.append(JobPosting(
                external_id=str(jid),
                ats_provider="smartrecruiters",
                company=slug,
                title=item.get("name", ""),
                location=loc_name if isinstance(loc_name, str) else "Remote",
                url=apply_url, apply_url=apply_url,
                description_raw=item.get("ref", "") and "" or "",
            ))
        log.info("SmartRecruiters %s: %d jobs", slug, len(jobs))
        return jobs


class RecruiteeScraper(BaseScraper):
    provider = "recruitee"

    async def fetch_board(self, slug: str) -> list[JobPosting]:
        slug = slug.strip().strip("/")
        try:
            data = await self.fetch_json(f"https://{slug}.recruitee.com/api/offers/")
        except Exception as e:
            log.warning("Recruitee %s failed: %s", slug, e)
            return []
        jobs = []
        for item in data.get("offers", []):
            careers = item.get("careers_url") or f"https://{slug}.recruitee.com/o/{item.get('slug','')}"
            loc = item.get("location") or ""
            if isinstance(loc, str):
                loc_name = loc
            else:
                loc_name = loc.get("name", "") if isinstance(loc, dict) else "Remote"
            jobs.append(JobPosting(
                external_id=str(item.get("id", careers)),
                ats_provider="recruitee",
                company=slug,
                title=item.get("title", ""),
                location=loc_name or "Remote",
                url=careers, apply_url=careers,
                description_raw=strip_html(item.get("description", "") or item.get("requirements", "")),
            ))
        log.info("Recruitee %s: %d jobs", slug, len(jobs))
        return jobs


class PersonioScraper(BaseScraper):
    provider = "personio"

    async def fetch_board(self, slug: str) -> list[JobPosting]:
        slug = slug.strip().strip("/")
        try:
            xml_text = await self.fetch_text(f"https://{slug}.jobs.personio.de/xml")
        except Exception as e:
            log.warning("Personio %s failed: %s", slug, e)
            return []
        try:
            root = ET.fromstring(xml_text)
        except ET.ParseError:
            return []
        jobs = []
        for pos in root.findall(".//position"):
            jid = pos.findtext("id", "")
            name = pos.findtext("name", "")
            office = pos.findtext("office", "")
            apply_url = f"https://{slug}.jobs.personio.de/job/{jid}" if jid else f"https://{slug}.jobs.personio.de/"
            desc = " ".join(
                t for t in [
                    pos.findtext("jobDescriptions/description/name", ""),
                    pos.findtext("jobDescriptions/description/text", ""),
                ] if t
            )
            jobs.append(JobPosting(
                external_id=jid, ats_provider="personio", company=slug,
                title=name, location=office or "Remote",
                url=apply_url, apply_url=apply_url,
                description_raw=strip_html(desc),
            ))
        log.info("Personio %s: %d jobs", slug, len(jobs))
        return jobs


class ArbeitnowScraper(BaseScraper):
    """Arbeitnow free job-board JSON API (no key, global remote-friendly)."""

    provider = "rss"
    API = "https://www.arbeitnow.com/api/job-board-api"

    async def fetch_feed(self) -> list[JobPosting]:
        try:
            data = await self.fetch_json(self.API)
        except Exception as e:
            log.warning("Arbeitnow fetch failed: %s", e)
            return []
        jobs = []
        for item in (data.get("data") or []) if isinstance(data, dict) else []:
            if not isinstance(item, dict):
                continue
            url = item.get("url") or ""
            loc = item.get("location") or ""
            remote = bool(item.get("remote"))
            jobs.append(JobPosting(
                external_id=str(item.get("slug") or url),
                ats_provider="rss",
                company=item.get("company_name", ""),
                title=item.get("title", ""),
                location=(loc or "Remote"),
                url=url, apply_url=url,
                description_raw=strip_html(item.get("description", "")),
                tags=item.get("tags") or [],
                posted_at=_epoch_iso(item.get("created_at")),
            ))
        log.info("Arbeitnow: %d jobs", len(jobs))
        return jobs

    async def fetch_board(self, slug: str):
        return await self.fetch_feed()


class JobspressoScraper(BaseScraper):
    """Jobspresso remote-jobs WordPress RSS feed (no key required)."""

    provider = "rss"
    FEED = "https://jobspresso.co/feed/"

    async def fetch_feed(self) -> list[JobPosting]:
        import feedparser
        try:
            raw = await self.fetch_text(self.FEED)
        except Exception as e:
            log.warning("Jobspresso fetch failed: %s", e)
            return []
        feed = feedparser.parse(raw)
        jobs = []
        for entry in feed.entries:
            link = getattr(entry, "link", "") or ""
            title = getattr(entry, "title", "") or ""
            # titles often look like "Company: Role" or "Role at Company"
            company = ""
            if ":" in title:
                company = title.split(":", 1)[0].strip()
            elif " at " in title.lower():
                company = title.rsplit(" at ", 1)[-1].strip()
            desc = getattr(entry, "summary", "") or getattr(entry, "description", "")
            jobs.append(JobPosting(
                external_id=getattr(entry, "id", link),
                ats_provider="rss",
                company=company,
                title=title,
                location="Remote",
                url=link, apply_url=link,
                description_raw=strip_html(desc),
                posted_at=_rss_date(entry),
            ))
        log.info("Jobspresso: %d jobs", len(jobs))
        return jobs

    async def fetch_board(self, slug: str):
        return await self.fetch_feed()


class TeamtailorScraper(BaseScraper):
    """Teamtailor career-site RSS: https://{slug}.teamtailor.com/jobs.rss"""

    provider = "teamtailor"

    async def fetch_board(self, slug: str) -> list[JobPosting]:
        slug = slug.strip().strip("/")
        try:
            raw = await self.fetch_text(f"https://{slug}.teamtailor.com/jobs.rss")
        except Exception as e:
            log.warning("Teamtailor %s failed: %s", slug, e)
            return []
        import feedparser
        feed = feedparser.parse(raw)
        jobs = []
        for entry in feed.entries:
            link = getattr(entry, "link", "") or ""
            title = getattr(entry, "title", "") or ""
            if not link or not title:
                continue
            company = getattr(entry, "author", "") or slug.replace("-", " ").title()
            desc = getattr(entry, "summary", "") or getattr(entry, "description", "")
            jobs.append(JobPosting(
                external_id=getattr(entry, "id", link),
                ats_provider="teamtailor",
                company=company,
                title=title,
                location="Remote" if "remote" in (desc[:500] + title).lower() else "",
                url=link, apply_url=link,
                description_raw=strip_html(desc),
                posted_at=_rss_date(entry),
            ))
        log.info("Teamtailor %s: %d jobs", slug, len(jobs))
        return jobs


def _epoch_iso(value) -> str:
    """Unix timestamp -> ISO-8601 UTC string ('' when absent/invalid)."""
    try:
        ts = int(value)
    except (TypeError, ValueError):
        return ""
    if ts <= 0:
        return ""
    from datetime import datetime, timezone
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()


def _rss_date(entry) -> str:
    """Best-effort ISO date from a feedparser entry."""
    for attr in ("published_parsed", "updated_parsed"):
        t = getattr(entry, attr, None)
        if t:
            try:
                return f"{t.tm_year:04d}-{t.tm_mon:02d}-{t.tm_mday:02d}T00:00:00+00:00"
            except Exception:
                pass
    return ""
