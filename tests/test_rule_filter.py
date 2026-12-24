"""Unit tests for the deterministic rule filter (remote-only policy)."""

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
        description_raw=(
            "We are hiring a software engineer to join our distributed team. "
            "This is a fully remote role open to candidates anywhere in the world. "
            "You will work with Python, REST APIs and SQL on product features. " * 3
        ),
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


def test_onsite_job_blocked():
    rf = RuleFilter()
    res = rf.evaluate(make_job(
        location="Berlin, Germany",
        description_raw="On-site role in our Berlin office. Hybrid schedule required. " * 10,
    ))
    assert not res.passed
    assert any("remote" in r or "geo" in r or "site" in r for r in res.reasons)


def test_geo_pinned_remote_blocked():
    rf = RuleFilter()
    res = rf.evaluate(make_job(location="Remote - United States"))
    assert not res.passed


def test_us_authorization_blocked():
    rf = RuleFilter()
    res = rf.evaluate(make_job(description_raw=(
        "Remote role. Candidates must be legally authorized to work in the United States. " * 10
    )))
    assert not res.passed


def test_existing_visa_required_blocked():
    rf = RuleFilter()
    res = rf.evaluate(make_job(description_raw=(
        "You must hold a valid US work visa or green card to apply. Remote worldwide. " * 10
    )))
    assert not res.passed


def test_global_remote_no_sponsorship_is_not_a_visa_blocker():
    rf = RuleFilter()
    res = rf.evaluate(make_job(description_raw=(
        "Remote worldwide. We are unable to provide visa sponsorship for this role. " * 10
    )))
    assert res.passed, res.reasons


def test_global_remote_does_not_need_visa_sponsorship():
    rf = RuleFilter()
    res = rf.evaluate(make_job(description_raw=(
        "Remote worldwide contractor role. No visa sponsorship is available because no relocation is required. " * 8
    )))
    assert res.passed, res.reasons


def test_onsite_visa_relocation_is_allowed_for_review():
    rf = RuleFilter()
    res = rf.evaluate(make_job(
        location="Berlin, Germany",
        description_raw=(
            "Junior software engineering role in Berlin. We offer visa sponsorship and relocation assistance "
            "for eligible international candidates. Python, TypeScript, databases, testing and APIs. " * 5
        ),
    ))
    assert res.passed, res.reasons


def test_security_clearance_blocked():
    rf = RuleFilter()
    res = rf.evaluate(make_job(description_raw="Active TS/SCI clearance required. Remote. " * 10))
    assert not res.passed


def test_thin_description_blocked():
    rf = RuleFilter()
    res = rf.evaluate(make_job(description_raw="Too short."))
    assert not res.passed


def test_spam_blocked():
    rf = RuleFilter()
    res = rf.evaluate(make_job(description_raw="Earn $5000 a week from home, no experience needed. " * 10))
    assert not res.passed
