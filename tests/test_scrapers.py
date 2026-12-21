"""Scraper normalization tests using mocked HTTP responses."""

import json

import pytest
import respx

from scrapers.ashby import AshbyScraper
from scrapers.greenhouse import GreenhouseScraper
from scrapers.lever import LeverScraper

GH_PAYLOAD = {
    "jobs": [
        {
            "id": 123,
            "title": "Software Engineer",
            "location": {"name": "Remote"},
            "absolute_url": "https://boards.greenhouse.io/acme/jobs/123",
            "content": "<p>Build things with Python.</p>",
        }
    ]
}

LEVER_PAYLOAD = [
    {
        "id": "abc",
        "text": "Backend Engineer",
        "categories": {"location": "Remote", "team": "Eng"},
        "hostedUrl": "https://jobs.lever.co/acme/abc",
        "applyUrl": "https://jobs.lever.co/acme/abc/apply",
        "descriptionPlain": "Python and SQL.",
        "tags": ["remote"],
    }
]

ASHBY_PAYLOAD = {
    "jobs": [
        {
            "id": "xyz",
            "title": "Mobile Engineer",
            "location": {"name": "Worldwide"},
            "descriptionHtml": "<p>Kotlin and Compose.</p>",
        }
    ],
    "organization": {"name": "Acme"},
}


@pytest.mark.asyncio
@respx.mock
async def test_greenhouse_parse():
    respx.get("https://boards-api.greenhouse.io/v1/boards/acme/jobs?content=true").mock(
        return_value=respx.MockResponse(200, json=GH_PAYLOAD)
    )
    async with GreenhouseScraper() as s:
        jobs = await s.fetch_board("acme")
    assert len(jobs) == 1
    j = jobs[0]
    assert j.title == "Software Engineer"
    assert j.ats_provider == "greenhouse"
    assert "Python" in j.description_raw


@pytest.mark.asyncio
@respx.mock
async def test_lever_parse():
    respx.get("https://api.lever.co/v0/postings/acme?mode=json").mock(
        return_value=respx.MockResponse(200, json=LEVER_PAYLOAD)
    )
    async with LeverScraper() as s:
        jobs = await s.fetch_board("acme")
    assert len(jobs) == 1
    j = jobs[0]
    assert j.apply_url.endswith("/apply")
    assert j.location == "Remote"


@pytest.mark.asyncio
@respx.mock
async def test_ashby_parse():
    respx.get("https://api.ashbyhq.com/posting-api/job-board/acme").mock(
        return_value=respx.MockResponse(200, json=ASHBY_PAYLOAD)
    )
    async with AshbyScraper() as s:
        jobs = await s.fetch_board("acme")
    assert len(jobs) == 1
    j = jobs[0]
    assert j.title == "Mobile Engineer"
    assert "Kotlin" in j.description_raw
    assert "ashbyhq.com" in j.apply_url
