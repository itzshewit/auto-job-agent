"""Unit tests for the deterministic rule filter."""

from filters.rule_filter import RuleFilter
from scrapers.base import JobPosting


def make_job(**kw) -> JobPosting:
    base = dict(
        external_id="1",
        ats_provider="greenhouse",
        company="Acme",
        title="Software Engineer",
        location="Remote - Worldwide",
        url="https://example.com/job/1",
        apply_url="https://example.com/apply/1",
        description_raw="We are hiring a software engineer. Remote worldwide.",
    )
    base.update(kw)
    return JobPosting(**base)


def test_global_remote_passes():
    rf = RuleFilter()
    res = rf.evaluate(make_job())
    assert res.passed, res.reasons


def test_senior_title_blocked():
    rf = RuleFilter()
    res = rf.evaluate(make_job(title="Senior Software Engineer"))
    assert not res.passed
    assert any("seniority" in r for r in res.reasons)


def test_staff_principal_blocked():
    rf = RuleFilter()
    for title in ("Staff Engineer", "Principal Engineer", "Engineering Manager", "Director of Eng"):
        assert not rf.evaluate(make_job(title=title)).passed, title


def test_us_only_geo_blocked():
    rf = RuleFilter()
    res = rf.evaluate(
        make_job(description_raw="This role is open to US citizens only. Must be authorized to work in the US.")
    )
    assert not res.passed


def test_must_reside_in_us_blocked():
    rf = RuleFilter()
    res = rf.evaluate(
        make_job(description_raw="Candidates must be located in the United States.")
    )
    assert not res.passed


def test_security_clearance_blocked():
    rf = RuleFilter()
    res = rf.evaluate(make_job(description_raw="Active TS/SCI clearance required."))
    assert not res.passed


def test_no_sponsorship_remote_still_passes():
    rf = RuleFilter()
    res = rf.evaluate(
        make_job(
            description_raw="Remote worldwide role. We are unable to provide visa sponsorship "
                            "for candidates already authorized to work."
        )
    )
    # remote-friendly mention should keep it eligible (LLM decides final)
    assert res.passed, res.reasons


def test_no_sponsorship_non_remote_blocked():
    rf = RuleFilter()
    res = rf.evaluate(
        make_job(
            title="Backend Engineer",
            location="Berlin, Germany",
            description_raw="On-site role in Berlin. No visa sponsorship available.",
        )
    )
    assert not res.passed
