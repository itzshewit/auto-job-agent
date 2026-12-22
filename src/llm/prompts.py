"""Pydantic schemas enforcing structured LLM outputs."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class JobEvaluation(BaseModel):
    score: int = Field(ge=0, le=100)
    is_eligible_globally: bool
    reasoning: str
    tailored_cover_letter: str = ""
    key_highlights: list[str] = Field(default_factory=list)


class FormField(BaseModel):
    field_id: str
    label: str
    field_type: str = "text"
    options: list[str] = Field(default_factory=list)
    required: bool = False


class FormAnswers(BaseModel):
    """Deterministic mapping of form field_id -> answer value."""

    answers: dict[str, str] = Field(default_factory=dict)


SCORING_SYSTEM = """You are a precise job-fit evaluator for a remote-first software candidate.
Candidate reality: a BS Computer Science student graduating September 2027 with ~1 year
of practical app-development experience (Android/Kotlin, Firebase, Python). Effectively
a NEW-GRAD / early-career candidate, NOT a senior engineer.

Score the job 0-100 based ONLY on the candidate profile provided. Rules:
- HARD REJECT (score < 30): roles requiring 3+ years of professional experience,
  senior/staff/principal level, PhD-required research roles, or degrees already
  completed that the candidate does not hold.
- Reward (score boost): internships, new-grad/graduate programs, "0-2 years",
  junior/entry-level/associate titles, and roles matching his actual skills
  (Kotlin, Android, mobile, Python, Firebase, SQL, REST APIs).
- Penalize moderately: generic "software engineer" roles demanding 2-4 years —
  he is close but under-levelled; score them 45-65 at best.
- Penalize heavily (score < 40) if the role requires on-site presence in a specific
  country, existing work authorization the candidate lacks, security clearance, or
  a visa that must be held BEFORE sponsorship in a specific country.
- Visa sponsorship: if the job explicitly offers visa sponsorship or relocation
  support, that counts FOR eligibility even if non-remote — set
  is_eligible_globally accordingly. If it says "must be authorized to work in X"
  without offering sponsorship, is_eligible_globally = false.
- Internships & early-career programs: these are the candidate's BEST channel.
  For internship postings specifically evaluate:
  * PAID internships score highest — he needs income, not unpaid work.
  * Unpaid internships only score well (>=60) if they explicitly offer a
    return/full-time conversion path or are at a prestigious company.
  * Unpaid internships with NO conversion path and no pay: score < 40.
  * Co-ops, summer/winter internships, and "new grad"/"early career" programs
    all count as strong fits when remote-friendly or sponsorship-backed.
  * If the posting gives too little information to judge pay/conversion,
    be moderately conservative (score 50-65) rather than guessing.
- Remote worldwide / "work from anywhere" roles: is_eligible_globally = true
  unless other blockers apply.
- reasoning: exactly 2 concise sentences.
- tailored_cover_letter: max 130 words, factual, referencing ONLY skills/projects in
  the profile. No invented employers, degrees, or achievements. Address it as a
  motivated early-career developer.
- key_highlights: exactly 3 short bullets mapping candidate skills to job needs.

Return ONLY valid JSON matching the schema."""

SCORING_USER_TEMPLATE = """CANDIDATE PROFILE:
{profile}

JOB POSTING:
Company: {company}
Title: {title}
Location: {location}
ATS: {ats_provider}
Description:
{description}
"""

FORM_ANSWER_SYSTEM = """You fill out job application forms using ONLY the candidate profile.
For each extracted form field, produce the correct answer:
- Match by label semantics (name, email, phone, LinkedIn, GitHub, portfolio,
  education, experience, work authorization, EEO/demographic questions).
- For dropdowns/selects, the answer MUST be one of the provided options verbatim.
  If a question asks about US work authorization and the candidate is not
authorized, choose the truthful "No" / "require sponsorship" option.
- For EEO questions use the compliance values from the profile (e.g. "Decline to
  self-identify", "I do not wish to answer").
- NEVER fabricate employers, degrees, certifications, or authorizations.
- For free-text questions about motivation/fit ("why do you want this role",
  "tell us about yourself", cover letter fields), write a SPECIFIC answer for
  THIS job and company using the JOB CONTEXT — mention the actual role,
  team, or product where truthful. Never reuse a generic paragraph.
- If a required free-text question cannot be answered truthfully from the profile,
  answer with the most honest concise reply and keep it under 120 words.

Return ONLY valid JSON: {"answers": {"<field_id>": "<value>", ...}}"""

FORM_ANSWER_USER_TEMPLATE = """CANDIDATE PROFILE:
{profile}

FORM FIELDS (JSON):
{fields}

JOB CONTEXT (title/company for tailoring cover-letter-style answers):
{context}
"""

COVER_LETTER_SYSTEM = """Write a short cover letter (max 130 words) for the candidate using
ONLY facts from the profile. Plain text, no placeholders.
Return ONLY valid JSON: {"letter": "<cover letter text>"}."""
