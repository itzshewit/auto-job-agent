"""Heuristic scorer used only when no LLM API key is configured.

Keeps the pipeline functional on day one; LLM scoring takes over
automatically once GEMINI_API_KEY or GROQ_API_KEY is set.
"""

from __future__ import annotations

import re

from config import Profile
from scrapers.base import JobPosting

_STOP = {
    "the", "and", "for", "with", "you", "your", "our", "are", "will", "who",
    "work", "team", "role", "job", "jobs", "experience", "years", "year",
    "ability", "strong", "plus", "etc", "including", "such", "like", "that",
    "this", "have", "has", "had", "not", "all", "any", "can", "may", "use",
}


def _tokens(text: str) -> set[str]:
    return {
        t for t in re.findall(r"[a-z0-9+#.]+", text.lower())
        if len(t) > 2 and t not in _STOP
    }


def heuristic_evaluate(job: JobPosting, profile: Profile):
    """Return a JobEvaluation-shaped object without calling any API."""
    from llm.prompts import JobEvaluation

    skills = {s.lower() for s in profile.preferences.skills}
    roles = {r.lower() for r in profile.preferences.target_roles}
    hay = _tokens(f"{job.title} {job.location} {job.description_raw[:8000]}")

    skill_hits = [s for s in skills if any(s in h or h in s for h in hay) and len(s) > 2]
    role_hits = [r for r in roles if any(tok in r.split() or r in hay for tok in r.split())]

    score = 35 + min(45, len(skill_hits) * 9) + min(15, len(role_hits) * 8)
    # cap below auto-submit threshold: heuristic scores must never trigger
    # zero-touch applications — they only reach the human approval tier
    score = max(5, min(89, score))

    highlights = [
        f"{s}: mentioned in posting" for s in skill_hits[:3]
    ] or ["General software role"]
    letter = (
        f"I am a software developer based in Ethiopia with experience building "
        f"native Android applications in Kotlin, integrating Firebase/Supabase "
        f"backends and REST APIs. {job.title} at {job.company} aligns with my "
        f"skills in {'/'.join(skill_hits[:3]) or 'mobile and backend development'}. "
        f"I am enthusiastic about contributing to your team."
    )[:130]

    return JobEvaluation(
        score=score,
        decision="REVIEW",  # heuristic jobs go to human-review lane, never auto-apply
        role_category="OTHER",
        location_verdict="GLOBAL_REMOTE",  # rule_filter already enforced remote+geo
        is_eligible_globally=True,  # rule_filter already enforced hard blockers
        reasoning=(
            f"Heuristic match: {len(skill_hits)} skill overlaps "
            f"({', '.join(skill_hits[:4]) or 'none'}). "
            f"{'Strong' if score >= 75 else 'Moderate'} fit pending LLM review."
        ),
        tailored_cover_letter=letter,
        key_highlights=highlights[:3],
    )
