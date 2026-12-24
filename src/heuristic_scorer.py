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

    title = job.title.lower()
    early = bool(re.search(r"\b(intern|junior|entry|graduate|new grad|apprentice|trainee)\b", title))
    worldwide = bool(re.search(r"\b(worldwide|global|anywhere|international|distributed)\b", f"{job.location} {job.description_raw}", re.I))
    technical = min(25, 8 + len(skill_hits) * 5 + len(role_hits) * 2)
    experience = 17 if early else min(15, 5 + len(skill_hits) * 2)
    geography = 18 if worldwide else 10
    education = 10 if early else 7
    income = 7 if re.search(r"\b(paid|salary|compensation|contract)\b", job.description_raw, re.I) else 4
    interview = min(10, 3 + len(skill_hits))
    career = 4 if early else 3
    breakdown = {
        "technical_role_suitability": technical,
        "experience_compatibility": experience,
        "geographical_eligibility": geography,
        "educational_eligibility": education,
        "compensation_income_potential": income,
        "interview_probability": interview,
        "career_development": career,
    }
    score = sum(breakdown.values())
    # cap below auto-submit threshold: heuristic scores must never trigger
    # zero-touch applications — they only reach the human approval tier
    capped_score = max(5, min(89, score))
    if capped_score != score:
        # Keep the persisted audit trail internally consistent even when the
        # heuristic safety cap prevents zero-touch routing.
        reduction = score - capped_score
        for key in ("career_development", "interview_probability", "compensation_income_potential", "technical_role_suitability"):
            delta = min(reduction, breakdown[key])
            breakdown[key] -= delta
            reduction -= delta
            if not reduction:
                break
    score = capped_score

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
        score_breakdown=breakdown,
        tier="TIER_2" if score >= 70 else "TIER_3",
        income_pipeline="IMMEDIATE" if re.search(r"\b(contract|intern|qa|support|freelance|evaluation)\b", title) else "LONG_TERM",
        geographical_eligibility="LIKELY" if worldwide else "UNCLEAR",
        visa_sponsorship="UNKNOWN",
        compensation="Paid; amount unknown" if income > 4 else "Unknown",
        deadline="Unknown",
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
