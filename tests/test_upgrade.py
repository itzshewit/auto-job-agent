"""Tests for the pipeline-upgrade fixes:

- LLM schema-drift auto-healing (JobEvaluation normalizer + responseSchema)
- Deterministic pre-filter rejection codes
- state_sync lifecycle-first export cap
- applied_today_count UTC rollover
"""

import json

import pytest

from filters.rule_filter import RuleFilter
from llm.prompts import JOB_EVALUATION_RESPONSE_SCHEMA, JobEvaluation
from scrapers.base import JobPosting


def make_posting(**kw) -> JobPosting:
    base = dict(
        external_id="1", ats_provider="greenhouse", company="Acme",
        title="Software Engineer", location="Remote - Worldwide",
        url="https://example.com/job/1", apply_url="https://example.com/apply/1",
        description_raw=(
            "We are hiring a software engineer to join our distributed team. "
            "This is a fully remote role open to candidates anywhere in the world. "
            "You will work with Python, REST APIs and SQL on product features. " * 3
        ),
    )
    base.update(kw)
    return JobPosting(**base)


# ---------------------------------------------------------------- LLM drift

_FULL_EVAL = {
    "is_genuine_active_role": True,
    "score": 86,
    "score_breakdown": {
        "technical_role_suitability": 22,
        "experience_compatibility": 17,
        "geographical_eligibility": 18,
        "educational_eligibility": 8,
        "compensation_income_potential": 8,
        "interview_probability": 8,
        "career_development": 5,
    },
    "tier": "TIER_1",
    "income_pipeline": "LONG_TERM",
    "geographical_eligibility": "CONFIRMED",
    "visa_sponsorship": "NOT_NEEDED",
    "compensation": "Unknown",
    "deadline": "Unknown",
    "role_category": "REMOTE_IMMEDIATE",
    "location_verdict": "GLOBAL_REMOTE",
    "graduation_date_compatible": True,
    "experience_match": True,
    "experience_gap_analysis": "",
    "extracted_ats_keywords": [],
    "matching_candidate_projects": [],
    "tailored_angles": [],
    "disqualification_reason": None,
    "decision": "AUTO_APPLY",
    "is_eligible_globally": True,
    "reasoning": "ok",
    "tailored_cover_letter": "",
    "key_highlights": [],
}


def test_valid_eval_passes():
    ev = JobEvaluation.model_validate(_FULL_EVAL)
    assert ev.score == 86
    assert ev.geographical_eligibility == "CONFIRMED"


def test_flattened_breakdown_score_recomputed():
    """The observed Gemini drift: breakdown fields at top level, no `score`."""
    payload = dict(_FULL_EVAL)
    payload.pop("score")
    payload.pop("score_breakdown")
    payload.update({
        "technical_role_suitability": 22,
        "experience_compatibility": 17,
        "geographical_eligibility": 18,
        "educational_eligibility": 8,
        "compensation_income_potential": 8,
        "interview_probability": 8,
        "career_development": 5,
    })
    ev = JobEvaluation.model_validate(payload)
    assert ev.score == 86  # 22+17+18+8+8+8+5
    assert set(ev.score_breakdown) == set(_FULL_EVAL["score_breakdown"])


def test_geo_zero_coerced_to_unclear():
    payload = dict(_FULL_EVAL)
    payload["geographical_eligibility"] = 0
    ev = JobEvaluation.model_validate(payload)
    assert ev.geographical_eligibility == "UNCLEAR"


def test_geo_null_and_uncertain_alias():
    for bad in (None, "", "UNCERTAIN", "uncertain"):
        payload = dict(_FULL_EVAL)
        payload["geographical_eligibility"] = bad
        ev = JobEvaluation.model_validate(payload)
        assert ev.geographical_eligibility == "UNCLEAR"


def test_nested_evaluation_unwrapped():
    payload = {"evaluation": dict(_FULL_EVAL)}
    ev = JobEvaluation.model_validate(payload)
    assert ev.score == 86


def test_missing_score_without_breakdown_still_fails_loudly():
    payload = dict(_FULL_EVAL)
    payload.pop("score")
    payload["score_breakdown"] = {}
    with pytest.raises(Exception):
        JobEvaluation.model_validate(payload)


def test_response_schema_shape():
    props = JOB_EVALUATION_RESPONSE_SCHEMA["properties"]
    required = set(JOB_EVALUATION_RESPONSE_SCHEMA["required"])
    for field in ("score", "score_breakdown", "geographical_eligibility",
                  "experience_match", "reasoning", "tailored_angles",
                  "tier", "decision", "location_verdict"):
        assert field in props and field in required, field
    assert props["geographical_eligibility"]["enum"] == [
        "CONFIRMED", "LIKELY", "UNCLEAR", "INELIGIBLE"]
    assert props["score"]["type"] == "integer"
    bd = props["score_breakdown"]
    assert set(bd["required"]) == set(_FULL_EVAL["score_breakdown"])


# ------------------------------------------------------------- pre-filter

def test_product_marketing_rejected_with_code():
    res = RuleFilter().evaluate(make_posting(title="Product Marketing Manager"))
    assert not res.passed
    assert "REJECT_FIELD" in res.codes or "REJECT_SENIORITY" in res.codes


def test_senior_ic_rejected():
    res = RuleFilter().evaluate(make_posting(title="Senior Backend Engineer"))
    assert not res.passed
    assert "REJECT_SENIORITY" in res.codes


def test_us_only_geo_rejected():
    res = RuleFilter().evaluate(make_posting(
        description_raw=(
            "This role is open to candidates anywhere in the world. "
            "This is a fully remote role open to candidates anywhere. "
            "US citizens only. Must be authorized to work in the US without "
            "sponsorship. Security clearance required. Python and SQL. " * 3)))
    assert not res.passed
    assert "REJECT_GEO" in res.codes


def test_no_visa_sponsorship_rejected():
    # onsite role with an explicit no-sponsorship statement -> geo reject.
    # (For worldwide-remote contractor roles the filter intentionally ignores
    # sponsorship language — no right-to-work is needed there.)
    res = RuleFilter().evaluate(make_posting(
        location="Munich, Germany",
        description_raw=(
            "On-site software engineering role in our Munich office. "
            "We do not offer visa sponsorship or relocation assistance. "
            "Python, SQL, REST APIs, debugging, product features. " * 3)))
    assert not res.passed
    assert "REJECT_GEO" in res.codes


def test_no_sponsorship_still_rejected_when_geo_pinned_remote():
    res = RuleFilter().evaluate(make_posting(
        location="Remote - United States",
        description_raw=(
            "Remote software engineering role for US-based candidates. "
            "We do not offer visa sponsorship. Must be authorized to work "
            "in the US. Python, SQL, REST APIs. " * 3)))
    assert not res.passed
    assert "REJECT_GEO" in res.codes


def test_yoe_requirement_rejected():
    res = RuleFilter().evaluate(make_posting(
        description_raw=(
            "Fully remote worldwide software engineer role. We are looking "
            "for someone with 5+ years of professional software experience. "
            "Python, SQL, REST APIs, distributed team. " * 3)))
    assert not res.passed
    assert "REJECT_YOE" in res.codes


def test_global_remote_new_grad_accepted():
    res = RuleFilter().evaluate(make_posting(
        title="Software Engineer — New Grad 2027",
        description_raw=(
            "Entry-level software engineering role, remote worldwide, open "
            "to new graduates. Python, React, SQL, REST APIs. We sponsor "
            "relocation for the right candidate. " * 3)))
    assert res.passed, res.reasons


# ------------------------------------------------------------- state_sync

@pytest.mark.asyncio
async def test_export_preserves_lifecycle_rows_beyond_cap(tmp_path, monkeypatch):
    from database import Database
    import state_sync

    monkeypatch.setattr(state_sync, "STATE_DIR", tmp_path)
    monkeypatch.setattr(state_sync, "MAX_EXPORTED_JOBS", 5)

    db = Database(tmp_path / "t.db")
    await db.init()
    lifecycle_statuses = ["APPLIED", "INTERVIEW", "OFFER", "PENDING_APPROVAL",
                          "AUTO_QUEUED", "MANUAL_ONLY"]
    for i, st in enumerate(lifecycle_statuses):
        jid = await db.upsert_job(dict(
            external_id=f"lc{i}", ats_provider="greenhouse", company="C",
            title="Eng", location="Remote", url=f"https://x/{i}",
            apply_url=f"https://x/{i}/a", description_raw="d"))
        await db.update_job(jid, status=st)
    # 10 discovery rows — exceeds the (patched) cap of 5
    for i in range(10):
        await db.upsert_job(dict(
            external_id=f"d{i}", ats_provider="greenhouse", company="C",
            title="Eng", location="Remote", url=f"https://y/{i}",
            apply_url=f"https://y/{i}/a", description_raw="d"))

    await state_sync.export_state(db)
    exported = json.loads((tmp_path / "jobs.json").read_text())["jobs"]
    statuses = {r["status"] for r in exported}
    # every lifecycle row survived even though discovery cap is 5
    assert statuses == set(lifecycle_statuses) | {"DISCOVERED"}
    assert sum(1 for r in exported if r["status"] == "DISCOVERED") <= 5


# --------------------------------------------------------- daily counter

@pytest.mark.asyncio
async def test_applied_today_count_resets_on_stale_date(tmp_path):
    from database import Database

    db = Database(tmp_path / "t.db")
    await db.init()
    # simulate yesterday's counter
    await db.set_state("daily_count_date", "2000-01-01")
    await db.set_state("daily_applied_count", "42")
    assert await db.applied_today_count() == 0
    n = await db.record_application()
    assert n == 1
    assert await db.applied_today_count() == 1
