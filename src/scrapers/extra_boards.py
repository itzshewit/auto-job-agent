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
