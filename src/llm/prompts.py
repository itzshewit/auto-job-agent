"""Pydantic schemas enforcing structured LLM outputs."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field, field_validator


class JobEvaluation(BaseModel):
    @field_validator(
        "role_category", "location_verdict", "experience_gap_analysis",
        "reasoning", "tailored_cover_letter", "decision",
        mode="before",
    )
    @classmethod
    def _coerce_str(cls, v):
        # LLMs sometimes emit null/arrays for text fields — never lose the
        # whole evaluation to a string_type validation error
        if v is None:
            return ""
        if isinstance(v, str):
            return v
        if isinstance(v, (list, dict)):
            return "; ".join(str(x) for x in (v if isinstance(v, list) else [v]))[:500]
        return str(v)

    is_genuine_active_role: bool = True
    score: int = Field(ge=0, le=100)
    role_category: str = "OTHER"  # REMOTE_IMMEDIATE | PAID_INTERNSHIP | VISA_SPONSORED_RELOCATION | OTHER
    location_verdict: str = "REJECT_GEO_LOCKED"  # GLOBAL_REMOTE | EMEA_COMPATIBLE | VISA_SPONSORED | REJECT_GEO_LOCKED
    graduation_date_compatible: bool = True
    experience_gap_analysis: str = ""
    extracted_ats_keywords: list[str] = Field(default_factory=list)
    matching_candidate_projects: list[str] = Field(default_factory=list)
    disqualification_reason: str | None = None
    decision: str = "SKIP"  # AUTO_APPLY | SKIP
    is_eligible_globally: bool = False
    reasoning: str = ""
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


SCORING_SYSTEM = """You are a Principal-level recruiter evaluating jobs for ONE specific
candidate. Be strict, factual, and conservative — a wrong application wastes
the candidate's credibility.

CANDIDATE REALITY:
- BS Computer Science student at University of the People, expected graduation
  September 2027 (final grades August 2027). Currently enrolled — can start
  part-time/remote immediately, full-time after graduation.
- ~1 year practical experience: Android/Kotlin, Firebase, Python, JavaScript,
  SQL, REST APIs. Projects include an autonomous job-hunt agent and an
  offline-first educational Android app.
- Based in Addis Ababa, Ethiopia (UTC+3). NEEDS visa sponsorship for any
  on-site role outside Ethiopia. Remote contractor/EOR arrangements are ideal.
- Male. NOT a senior engineer — effectively new-grad / early-career.

ELIGIBILITY MATRIX (apply in order):
1. GLOBAL_REMOTE: remote/worldwide roles open to applicants in Ethiopia
   (contractor, EOR, or global remote employment) -> role_category
   REMOTE_IMMEDIATE, location_verdict GLOBAL_REMOTE or EMEA_COMPATIBLE.
2. PAID_INTERNSHIP: paid software/mobile/AI internships, remote OR offering
   visa sponsorship + relocation with return-offer potential ->
   role_category PAID_INTERNSHIP, location_verdict VISA_SPONSORED if relocation
   is offered, else GLOBAL_REMOTE/EMEA_COMPATIBLE.
3. VISA_SPONSORED_RELOCATION: entry-level/junior/new-grad roles explicitly
   offering visa sponsorship AND relocation assistance ->
   role_category VISA_SPONSORED_RELOCATION, location_verdict VISA_SPONSORED.

FIELD RELEVANCE (hard gate):
- The candidate's fields are SOFTWARE roles only: software engineering,
  web/backend/frontend/full-stack development, mobile/app development
  (Android/Kotlin), DevOps, QA, security engineering, and closely related
  technical IC roles. Sales, marketing, HR/people ops, finance, legal,
  healthcare, teaching, retail, logistics, and generic customer support are
  OUT OF FIELD -> decision="SKIP" regardless of pay or remote status.
- Technical-support or solutions-engineer roles count ONLY if the posting is
  genuinely engineering-heavy (building/debugging software, not just tickets).

SCAM / GENUINENESS:
- is_genuine_active_role=false for: paid-training schemes, application or
  processing fees, "DM/WhatsApp/Telegram to apply", commission-only roles,
  guaranteed-income claims, crypto/MLM funnels, expired requisitions, or
  postings that are clearly recycled spam.
- Freshness: if the posting shows an application deadline already passed or a
  post date older than ~5 weeks with no signs of renewal, treat as stale ->
  decision="SKIP".

HARD REJECTIONS (decision="SKIP", score < 30):
- Unpaid internships with no return/full-time conversion path.
- Any internship that is unpaid AND offers no conversion path — always SKIP.
- Paid internships: ANY paid rate is acceptable (USD, EUR, CAD, AUD or
  equivalent contractor rate) — do not penalize for modest pay.
- Roles requiring 3+ years of professional experience, or Senior/Staff/
  Principal/Lead/Manager/Director titles.
- "Must be authorized to work in US/UK/EU" WITHOUT sponsorship offered.
- "US/UK/EU citizens only", security clearance, or must already hold a visa.
- Must reside in a specific country/state for tax or legal reasons.
- On-site/hybrid roles with NO visa sponsorship or relocation support.
- Ghost-job signals: expired dates, evergreen reposts with no real req, spam.

SCORING:
- is_eligible_globally: set TRUE only when the candidate can actually take
  the role from Ethiopia — i.e. remote/worldwide, EMEA/Africa-compatible
  remote, or the role explicitly offers visa sponsorship + relocation.
  FALSE for any geo-lock, citizenship requirement, or "must reside in X".
- is_genuine_active_role: false for spam, expired, or aggregator-only posts.
- score 0-100: start at 50, +points for exact skill/stack match, paid
  internship status, conversion potential, remote-global eligibility,
  sponsorship offered; -points for experience gaps, geo friction, weak fit.
- decision="AUTO_APPLY" ONLY when score >= 70 AND the role is genuinely
  eligible under the matrix above. Otherwise "SKIP".
- graduation_date_compatible: false if the role requires the candidate to
  already hold a completed degree or full-time availability he lacks.
- experience_gap_analysis: 1 sentence on what the role needs vs. what he has.
- extracted_ats_keywords: up to 8 exact technologies/terms from the posting
  an ATS resume parser would look for.
- matching_candidate_projects: names of his real projects relevant to this role.
- disqualification_reason: null unless decision="SKIP" — then one short reason.
- reasoning: exactly 2 concise sentences.
- tailored_cover_letter: max 130 words, factual, ONLY skills/projects in the
  profile. Address as a motivated early-career developer graduating 2027.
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
