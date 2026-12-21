"""Unit tests for the SQLite persistence layer (dedupe + daily cap)."""

import pytest

from database import Database


@pytest.fixture
async def db(tmp_path):
    d = Database(tmp_path / "test.db")
    await d.init()
    yield d


def job(url="https://x.com/j/1", **kw):
    base = dict(
        external_id="1", ats_provider="greenhouse", company="Acme",
        title="Engineer", location="Remote", url=url,
        apply_url=url + "/apply", description_raw="desc",
    )
    base.update(kw)
    return base


@pytest.mark.asyncio
async def test_insert_and_dedupe(db):
    jid = await db.upsert_job(job())
    assert jid is not None
    # same URL -> ignored
    assert await db.upsert_job(job()) is None
    counts = await db.status_counts()
    assert counts.get("DISCOVERED") == 1


@pytest.mark.asyncio
async def test_get_and_update(db):
    jid = await db.upsert_job(job())
    await db.update_job(jid, match_score=88, drafted_answers={"a": "b"})
    row = await db.get_job(jid)
    assert row["match_score"] == 88
    assert "a" in row["drafted_answers_json"]


@pytest.mark.asyncio
async def test_daily_cap_counter(db):
    s = __import__("config").get_settings()
    # fresh db -> count 0
    assert await db.applied_today_count() == 0
    for _ in range(3):
        await db.record_application()
    assert await db.applied_today_count() == 3


@pytest.mark.asyncio
async def test_pause_state(db):
    assert not await db.is_paused()
    await db.set_paused(True)
    assert await db.is_paused()
    await db.set_paused(False)
    assert not await db.is_paused()


@pytest.mark.asyncio
async def test_sources_unique(db):
    assert await db.add_source("greenhouse", "acme")
    assert not await db.add_source("greenhouse", "acme")  # dup ignored
    srcs = await db.active_sources("greenhouse")
    assert len(srcs) == 1
