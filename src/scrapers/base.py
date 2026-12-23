"""Normalized job posting model + scraper base class."""

from __future__ import annotations

import abc
import logging
import re
from dataclasses import dataclass, field
from html import unescape
from typing import Any

import httpx

log = logging.getLogger(__name__)

_TAG_RE = re.compile(r"<[^>]+>")


def strip_html(html: str | None) -> str:
    if not html:
        return ""
    text = _TAG_RE.sub(" ", html)
    return re.sub(r"\s+", " ", unescape(text)).strip()


@dataclass
class JobPosting:
    external_id: str
    ats_provider: str
    company: str
    title: str
    location: str
    url: str
    apply_url: str
    description_raw: str = ""
    tags: list[str] = field(default_factory=list)
    posted_at: str = ""  # ISO date when the ATS exposes it

    def to_db_dict(self) -> dict[str, Any]:
        return {
            "external_id": self.external_id,
            "ats_provider": self.ats_provider,
            "company": self.company,
            "title": self.title,
            "location": self.location,
            "url": self.url,
            "apply_url": self.apply_url,
            "description_raw": self.description_raw[:50000],
            "posted_at": self.posted_at,
        }


class BaseScraper(abc.ABC):
    provider: str = "other"

    def __init__(self, timeout: int = 30, user_agent: str | None = None) -> None:
        self.timeout = timeout
        self._client = httpx.AsyncClient(
            timeout=timeout,
            headers={
                "User-Agent": user_agent
                or "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/124.0 Safari/537.36",
                "Accept": "application/json, text/html, */*",
            },
            follow_redirects=True,
        )

    async def close(self) -> None:
        await self._client.aclose()

    async def __aenter__(self) -> "BaseScraper":
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await self.close()

    @abc.abstractmethod
    async def fetch_board(self, slug: str) -> list[JobPosting]:
        """Fetch all postings for an ATS board slug."""

    async def fetch_json(self, url: str, **kwargs: Any) -> Any:
        r = await self._client.get(url, **kwargs)
        r.raise_for_status()
        return r.json()

    async def fetch_text(self, url: str, **kwargs: Any) -> str:
        r = await self._client.get(url, **kwargs)
        r.raise_for_status()
        return r.text
