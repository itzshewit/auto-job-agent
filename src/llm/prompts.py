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
Score the job 0-100 based ONLY on the candidate profile provided. Rules:
- Penalize heavily (score < 40) if the role requires on-site presence in a specific
  country, US work authorization the candidate lacks, security clearance, or seniority
  far above the candidate's experience.
- Reward strong skill overlap (languages, frameworks, domains) and remote/worldwide
  eligibility.
- is_eligible_globally = true only if a candidate based in Ethiopia with no US work
  authorization and visa sponsorship need could realistically apply.
- reasoning: exactly 2 concise sentences.
- tailored_cover_letter: max 130 words, factual, referencing ONLY skills/projects in
  the profile. No invented employers, degrees, or achievements.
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
