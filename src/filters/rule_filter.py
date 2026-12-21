"""Deterministic pre-LLM filter enforcing hard eligibility constraints."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scrapers.base import JobPosting

# Seniority / level blockers
SENIORITY_BLOCKERS = re.compile(
    r"\b(senior|sr\.?|staff|principal|lead|leader|manager|director|vp|vice president|"
    r"head of|chief|iii|iv|distinguished)\b",
    re.I,
)

# Geo / authorization blockers — applied to title+location+description
GEO_BLOCKERS = [
    (re.compile(r"\b(us|u\.s\.|united states|usa)\s+citizens?\s+only\b", re.I), "US citizens only"),
    (re.compile(r"\bmust\s+(be\s+)?(located|reside|residing|based)\s+in\s+the\s+(us|united states|usa|uk|united kingdom|canada|australia|germany|france)\b", re.I), "must reside in specific country"),
    (re.compile(r"\b(right to work|work authorization|work permit)\s+(in\s+)?(the\s+)?(uk|eu|european union|canada|australia)\b", re.I), "country-specific work authorization required"),
    (re.compile(r"\b(eu|uk|us)\s+citizens?\s+only\b", re.I), "citizenship restriction"),
    (re.compile(r"\bactive\s+(security\s+)?clearance\b|\bts/sci\b|\bsecret\s+clearance\b", re.I), "security clearance required"),
    (re.compile(r"\bw-?2\s+(employee|only)\b|\b1099\s+only\b", re.I), "US tax status (W2/1099) only"),
]

NO_SPONSORSHIP = re.compile(
    r"\bno\s+(visa\s+)?sponsorship\b|\bsponsorship\s+not\s+(available|provided|offered)\b", re.I
)

# Signals that a job is globally remote friendly
REMOTE_OK = re.compile(
    r"\b(remote|anywhere|worldwide|global|distributed|work from anywhere|"
    r"emea|apac|utc\+?3|any timezone|all timezones)\b",
    re.I,
)

ON_SITE_HINT = re.compile(
    r"\b(on-?site|in-?office|hybrid|must\s+commute|relocation\s+to)\b", re.I
)


@dataclass
class FilterResult:
    passed: bool
    reasons: list[str]


class RuleFilter:
    """Cheap deterministic gate run before spending LLM tokens."""

    def __init__(self, allow_seniority_in_title: bool = False) -> None:
        self.allow_seniority_in_title = allow_seniority_in_title

    def evaluate(self, job: "JobPosting | dict") -> FilterResult:
        title = self._get(job, "title") or ""
        location = self._get(job, "location") or ""
        description = self._get(job, "description_raw") or ""
        reasons: list[str] = []

        # --- seniority blockers on title ---
        m = SENIORITY_BLOCKERS.search(title)
        if m:
            reasons.append(f"seniority blocker in title: '{m.group(0)}'")

        # --- geo / auth blockers ---
        haystack = f"{location}\n{description[:8000]}"
        for pattern, label in GEO_BLOCKERS:
            if pattern.search(haystack):
                reasons.append(f"geo/authorization blocker: {label}")

        # --- no-sponsorship only blocks non-remote-friendly roles ---
        text_all = f"{title}\n{location}\n{description[:8000]}"
        if NO_SPONSORSHIP.search(text_all) and not REMOTE_OK.search(text_all):
            reasons.append("no visa sponsorship + not remote-friendly")

        # --- on-site only with geo pin ---
        if ON_SITE_HINT.search(location or "") and not REMOTE_OK.search(text_all):
            reasons.append("on-site/hybrid role, not remote")

        # dedupe reasons
        reasons = list(dict.fromkeys(reasons))
        return FilterResult(passed=not reasons, reasons=reasons)

    @staticmethod
    def _get(job: "JobPosting | dict", key: str) -> str:
        if isinstance(job, dict):
            return str(job.get(key) or "")
        return str(getattr(job, key, "") or "")
