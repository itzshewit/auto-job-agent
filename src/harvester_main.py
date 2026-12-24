"""Harvester entrypoint: scheduled scraping -> rule filter -> LLM scoring -> queue.

Runs every 3h via systemd timer. Discovers jobs from ATS APIs + RSS feeds,
dedupes via SQLite, applies deterministic filters, scores survivors with the
LLM, drafts answers, and either auto-queues (score >= 90) or marks
PENDING_APPROVAL (75-89) for Telegram review.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sys
import traceback
from pathlib import Path

# ensure src/ importable when run as script
sys.path.insert(0, str(Path(__file__).resolve().parent))

from config import get_settings, load_profile, load_search_targets  # noqa: E402
from database import Database  # noqa: E402
from filters.rule_filter import RuleFilter  # noqa: E402
from llm import get_llm_client  # noqa: E402
from scrapers.ashby import AshbyScraper  # noqa: E402
from scrapers.base import JobPosting  # noqa: E402
from scrapers.discovery import discover_new_slugs  # noqa: E402
from scrapers.greenhouse import GreenhouseScraper  # noqa: E402
from scrapers.lever import LeverScraper  # noqa: E402
from scrapers.extra_boards import (  # noqa: E402
    JobicyScraper,
    PersonioScraper,
    RecruiteeScraper,
    RemoteOKScraper,
    SmartRecruitersScraper,
    WorkingNomadsScraper,
)
from scrapers.github_lists import GitHubListsScraper  # noqa: E402
from scrapers.workable import WorkableScraper  # noqa: E402
from scrapers.rss_boards import (  # noqa: E402
    HimalayasScraper,
    RemotiveScraper,
    WeWorkRemotelyScraper,
    detect_ats,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler(get_settings().log_dir + "/harvester.log"),
    ],
)
log = logging.getLogger("harvester")

SCRAPERS = {
    "greenhouse": GreenhouseScraper,
    "lever": LeverScraper,
    "ashby": AshbyScraper,
}

RSS_SCRAPERS = [
    RemotiveScraper,
    WeWorkRemotelyScraper,
    HimalayasScraper,
    JobicyScraper,
    WorkingNomadsScraper,
    RemoteOKScraper,
]

EXTRA_BOARD_SCRAPERS = {
    "smartrecruiters": SmartRecruitersScraper,
    "recruitee": RecruiteeScraper,
    "personio": PersonioScraper,
    "workable": WorkableScraper,
}

AUTO_APPLY_PROVIDERS = ("greenhouse", "lever", "ashby")

# the apply URL must actually live on the ATS domain — RSS/list jobs often
# carry ats_provider="greenhouse" while linking to a company careers page
# (?gh_jid=...), which the engine cannot submit through reliably
_APPLY_DOMAINS = {
    "greenhouse": "greenhouse.io",
    "lever": "lever.co",
    "ashby": "ashbyhq.com",
}


def _auto_apply_supported(posting: JobPosting) -> bool:
    if posting.ats_provider not in AUTO_APPLY_PROVIDERS:
        return False
    domain = _APPLY_DOMAINS.get(posting.ats_provider, "")
    target = (posting.apply_url or posting.url or "").lower()
    return domain in target


def _alert_crash(exc: BaseException) -> None:
    """Best-effort Telegram crash alert (sync context)."""
    try:
        import httpx

        s = get_settings()
        if not (s.telegram_bot_token and s.admin_telegram_id):
            return
        tb = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
        text = f"🚨 harvester crash\n<pre>{tb[-3000:]}</pre>"
        httpx.post(
            f"https://api.telegram.org/bot{s.telegram_bot_token}/sendMessage",
            json={"chat_id": s.admin_telegram_id, "text": text, "parse_mode": "HTML"},
            timeout=15,
        )
    except Exception:
        pass


async def collect_jobs(db: Database) -> list[JobPosting]:
    """Harvest all configured boards + RSS feeds."""
    postings: list[JobPosting] = []
    s = get_settings()
    targets = load_search_targets()

    # seed static targets into ats_sources
    await db.seed_sources(targets)

    async with GreenhouseScraper(timeout=get_settings().request_timeout_seconds) as gh, \
               LeverScraper(timeout=get_settings().request_timeout_seconds) as lv, \
               AshbyScraper(timeout=get_settings().request_timeout_seconds) as ash:
        scrapers = {"greenhouse": gh, "lever": lv, "ashby": ash}
        for provider, scraper in scrapers.items():
            sources = await db.active_sources(provider)
            for src in sources[: get_settings().harvester_batch_limit]:
                try:
                    jobs = await scraper.fetch_board(src["company_slug"])
                    postings.extend(jobs)
                    await db.mark_source_scraped(src["id"])
                except Exception as e:
                    log.warning("board %s/%s failed: %s", provider, src["company_slug"], e)
                    if "404" in str(e):
                        await db.deactivate_source(provider, src["company_slug"])

    # slug-based boards (smartrecruiters, recruitee, personio)
    async with SmartRecruitersScraper(timeout=s.request_timeout_seconds) as sr, \
               RecruiteeScraper(timeout=s.request_timeout_seconds) as rc, \
               PersonioScraper(timeout=s.request_timeout_seconds) as ps, \
               WorkableScraper(timeout=s.request_timeout_seconds) as wk:
        extra = {"smartrecruiters": sr, "recruitee": rc, "personio": ps,
                 "workable": wk}
        for provider, scraper in extra.items():
            for src in (await db.active_sources(provider))[: s.harvester_batch_limit]:
                try:
                    postings.extend(await scraper.fetch_board(src["company_slug"]))
                    await db.mark_source_scraped(src["id"])
                except Exception as e:
                    log.warning("board %s/%s failed: %s", provider, src["company_slug"], e)
                    if "404" in str(e):
                        await db.deactivate_source(provider, src["company_slug"])

    # RSS feeds
    for cls in RSS_SCRAPERS:
        async with cls(timeout=s.request_timeout_seconds) as sc:
            try:
                postings.extend(await sc.fetch_feed())
            except Exception as e:
                log.warning("RSS scraper %s failed: %s", cls.__name__, e)

    # curated GitHub career lists (SimplifyJobs internships / new-grad)
    gh_lists = targets.get("github_lists") or []
    if gh_lists:
        async with GitHubListsScraper(
            repos=gh_lists, timeout=s.request_timeout_seconds
        ) as gl:
            try:
                postings.extend(await gl.fetch_feed())
            except Exception as e:
                log.warning("github lists scraper failed: %s", e)

    # enrich curated-list jobs (thin rows) with real employer descriptions
    # so geo/remote/sponsorship/pay filters judge actual content
    try:
        from scrapers.enrich import enrich_postings
        await enrich_postings(postings)
    except Exception as e:
        log.warning("description enrichment failed: %s", e)

    # retag RSS jobs whose apply link points at a supported ATS
    for p in postings:
        if p.ats_provider == "rss":
            detected = detect_ats(p.apply_url)
            if detected != "rss":
                p.ats_provider = detected
    return postings


async def run_harvest() -> dict[str, int]:
    s = get_settings()
    profile = load_profile()
    db = Database()
    await db.init()
    llm = get_llm_client()
    rule_filter = RuleFilter()

    stats = {"fetched": 0, "duplicates": 0, "filtered": 0, "scored": 0,
             "auto_queued": 0, "pending": 0, "manual": 0, "errors": 0}

    # give FAILED jobs from previous days another chance — but ONLY scoring
    # failures. Apply-stage failures stay permanent so a job can never be
    # re-queued and double-applied after its row is deleted.
    try:
        async with db.session() as conn:
            await conn.execute(
                "DELETE FROM jobs WHERE status='FAILED' "
                "AND error_log LIKE 'scoring error%' "
                "AND created_at < datetime('now','-1 day')"
            )
            await conn.commit()
    except Exception:
        pass

    postings = await collect_jobs(db)
    stats["fetched"] = len(postings)
    log.info("Harvested %d raw postings", len(postings))

    # load the full known-URL set once — per-posting get_job_by_url() opens a
    # fresh SQLite connection each call (12k+ connections/run was a major
    # bottleneck); in-memory dedupe is equivalent since url is UNIQUE
    known_urls: set[str] = set()
    try:
        async with db.session() as conn:
            cur = await conn.execute("SELECT url FROM jobs")
            known_urls = {r["url"] for r in await cur.fetchall()}
    except Exception as e:
        log.warning("known-url preload failed, falling back to per-job lookup: %s", e)

    # 24h discovery check
    last_disc = await db.get_state("last_discovery", "")
    if load_search_targets().get("discovery", {}).get("enabled") and last_disc != __import__("datetime").date.today().isoformat():
        try:
            await discover_new_slugs(db)
            await db.set_state("last_discovery", __import__("datetime").date.today().isoformat())
        except Exception as e:
            log.warning("discovery failed: %s", e)

    autonomy = profile.autonomy
    apply_min = autonomy.auto_apply_min_score
    new_manual: list[dict] = []
    new_pending: list[dict] = []
    gh_list_scored = 0  # cap LLM spend on thin-description list jobs
    GH_LIST_LLM_CAP = 80

    # pre-rank by cheap skill/role relevance so the LLM budget is spent
    # on the best-fitting jobs first (quality > quantity)
    postings.sort(key=lambda p: _relevance(p, profile), reverse=True)

    for posting in postings:
        # dedupe (in-memory set; fall back to DB lookup if preload failed)
        if known_urls:
            if posting.url in known_urls:
                stats["duplicates"] += 1
                continue
        else:
            existing = await db.get_job_by_url(posting.url)
            if existing:
                stats["duplicates"] += 1
                continue

        # deterministic pre-filter
        fr = rule_filter.evaluate(posting)
        if not fr.passed:
            await db.upsert_job({**posting.to_db_dict(), "status": "FILTERED_OUT"})
            known_urls.add(posting.url)
            stats["filtered"] += 1
            continue

        job_id = await db.upsert_job(posting.to_db_dict())
        if job_id is None:
            stats["duplicates"] += 1
            continue
        known_urls.add(posting.url)

        # LLM scoring with daily free-tier budget; heuristic fallback beyond it
        # or whenever the LLM call itself fails (429/5xx) — never lose a job to FAILED
        used_llm = False
        is_gh_list = "github_career_list" in (posting.tags or [])
        gh_capped = is_gh_list and gh_list_scored >= GH_LIST_LLM_CAP
        try:
            if llm.providers and await _llm_budget_ok(db) and not gh_capped:
                try:
                    ev = await llm.evaluate_job(
                        company=posting.company, title=posting.title,
                        location=posting.location, ats_provider=posting.ats_provider,
                        description=posting.description_raw,
                        profile_text=profile.to_prompt_context(),
                    )
                    await _llm_budget_consume(db)
                    used_llm = True
                    if is_gh_list:
                        gh_list_scored += 1
                except Exception as e:
                    log.warning("LLM scoring failed for %s (%s) — heuristic fallback", posting.url, e)
                    from heuristic_scorer import heuristic_evaluate
                    ev = heuristic_evaluate(posting, profile)
            else:
                from heuristic_scorer import heuristic_evaluate

                if llm.providers and gh_capped:
                    log.info("github-list LLM cap reached — heuristic for %s", posting.url)
                elif llm.providers:
                    log.info("LLM daily budget reached — heuristic for %s", posting.url)
                ev = heuristic_evaluate(posting, profile)
        except Exception as e:
            log.warning("scoring failed entirely for %s: %s", posting.url, e)
            await db.set_status(job_id, "FAILED", f"scoring error: {e}")
            stats["errors"] += 1
            continue

        await _route_evaluation(
            db, job_id, posting, ev, used_llm, apply_min,
            stats, new_pending, new_manual,
        )

        # polite delay between LLM calls (free-tier rate limits)
        await asyncio.sleep(s.llm_call_delay_seconds if llm.providers else 0.05)

    # second pass: re-score previously evaluated jobs under the CURRENT prompt —
    # this is what refills the apply queue as filters/prompts improve over time
    try:
        await _reevaluate(db, llm, profile, apply_min, stats,
                          new_pending, new_manual)
    except Exception as e:
        log.warning("re-evaluation pass failed: %s", e)

    log.info("Harvest complete: %s", stats)
    try:
        await db.set_state("last_harvest",
                           __import__("datetime").datetime.now(
                               __import__("datetime").timezone.utc).isoformat())
    except Exception:
        pass
    await _send_digest(stats, new_manual, new_pending)
    return stats


def _fit_payload(ev) -> dict:
    return {
        "tailored_cover_letter": ev.tailored_cover_letter,
        "key_highlights": ev.key_highlights,
        "fit": {
            "score_breakdown": getattr(ev, "score_breakdown", {}),
            "tier": getattr(ev, "tier", "REJECTED"),
            "income_pipeline": getattr(ev, "income_pipeline", "LONG_TERM"),
            "geographical_eligibility": getattr(ev, "geographical_eligibility", "UNCLEAR"),
            "visa_sponsorship": getattr(ev, "visa_sponsorship", "UNKNOWN"),
            "compensation": getattr(ev, "compensation", "Unknown"),
            "deadline": getattr(ev, "deadline", "Unknown"),
            "role_category": getattr(ev, "role_category", "OTHER"),
            "location_verdict": getattr(ev, "location_verdict", ""),
            "extracted_ats_keywords": getattr(ev, "extracted_ats_keywords", []),
            "matching_candidate_projects": getattr(ev, "matching_candidate_projects", []),
            "experience_gap_analysis": getattr(ev, "experience_gap_analysis", ""),
            "decision": getattr(ev, "decision", ""),
            "disqualification_reason": getattr(ev, "disqualification_reason", None),
        },
    }


async def _route_evaluation(
    db: Database, job_id: int, posting: JobPosting, ev, used_llm: bool,
    apply_min: int, stats: dict, new_pending: list, new_manual: list,
) -> None:
    """Persist evaluation + route job to AUTO_QUEUED / PENDING / MANUAL / OUT."""
    await db.update_job(
        job_id,
        match_score=ev.score,
        match_reasoning=ev.reasoning,
        drafted_answers=_fit_payload(ev),
    )
    stats["scored"] += 1

    # is_eligible_globally defaults False — recover when the model omitted it
    # but still returned a concrete eligible location verdict
    location_verdict = getattr(ev, "location_verdict", "") or ""
    eligible = ev.is_eligible_globally or location_verdict in (
        "GLOBAL_REMOTE", "EMEA_COMPATIBLE", "VISA_SPONSORED")

    # ghost/spam or LLM-rejected -> out, regardless of score
    if (not eligible or ev.score < apply_min
            or not getattr(ev, "is_genuine_active_role", True)
            or getattr(ev, "decision", "SKIP") == "SKIP"
            # verdict fields only exist on real LLM evals — heuristic
            # JobEvaluations carry the REJECT_GEO_LOCKED model default
            or (used_llm and location_verdict == "REJECT_GEO_LOCKED")
            or getattr(ev, "graduation_date_compatible", True) is False):
        await db.set_status(job_id, "FILTERED_OUT", ev.reasoning)
        return

    supported = _auto_apply_supported(posting)
    decision = getattr(ev, "decision", "") or ""
    # Zero-touch submission is reserved for verified Tier 1 roles. The LLM's
    # recommendation is not sufficient on its own: explicit geographic
    # evidence and the profile's auto-submit threshold are mandatory.
    tier = getattr(ev, "tier", "")
    geo = getattr(ev, "geographical_eligibility", "UNCLEAR")
    auto_threshold = load_profile().autonomy.auto_submit_min_score
    if (supported and used_llm and decision == "AUTO_APPLY"
            and tier == "TIER_1" and geo == "CONFIRMED"
            and ev.score >= auto_threshold):
        # full auto-apply: worker fills & submits without human approval
        await db.set_status(job_id, "AUTO_QUEUED")
        stats["auto_queued"] += 1
    elif supported:
        # heuristic-scored only -> human glance on dashboard first
        await db.set_status(job_id, "PENDING_APPROVAL")
        stats["pending"] += 1
        new_pending.append({"t": posting.title, "c": posting.company,
                            "s": ev.score, "u": posting.apply_url})
    else:
        # complex/manual portal -> dashboard card with link + drafted answers
        await db.set_status(job_id, "MANUAL_ONLY", "unsupported ATS portal")
        stats["manual"] += 1
        new_manual.append({"t": posting.title, "c": posting.company,
                           "s": ev.score, "u": posting.apply_url})


async def _reevaluate(
    db: Database, llm, profile, apply_min: int,
    stats: dict, new_pending: list, new_manual: list,
) -> None:
    """Re-score stored jobs (PENDING_APPROVAL / FILTERED_OUT with a score)
    under the current prompt so improved filters can promote them.

    Ordering matters: the heuristic match_score is noisy (it once scored a
    business analyst 89), so we fetch a wide pool, re-apply the free
    deterministic rule filter, then rank by cheap keyword relevance before
    spending any LLM calls."""
    s = get_settings()
    rule_filter = RuleFilter()
    rows = await db.reeval_candidates(limit=1500)
    if not rows:
        return

    # build postings, drop deterministic failures for free, rank by relevance
    pool: list[tuple[int, dict, JobPosting]] = []
    for row in rows:
        posting = JobPosting(
            external_id=row.get("external_id") or "",
            ats_provider=row.get("ats_provider") or "other",
            company=row.get("company") or "",
            title=row.get("title") or "",
            location=row.get("location") or "",
            url=row.get("url") or "",
            apply_url=row.get("apply_url") or row.get("url") or "",
            description_raw=row.get("description_raw") or "",
            posted_at=row.get("posted_at") or "",
        )
        fr = rule_filter.evaluate(posting)
        if not fr.passed:
            # permanently exclude hard failures so they never re-enter the
            # pool — except thin-description list jobs which may enrich later
            only_thin_desc = all(
                "description" in r for r in fr.reasons
            )
            if not only_thin_desc:
                await db.update_job(
                    row["id"],
                    status="FILTERED_OUT",
                    drafted_answers={"fit": {
                        "decision": "SKIP",
                        "disqualification_reason": "; ".join(fr.reasons)[:300],
                    }},
                )
            continue
        pool.append((_relevance(posting, profile), row, posting))

    pool.sort(key=lambda x: x[0], reverse=True)
    top = pool[:120]
    if not top:
        return
    log.info("re-evaluating %d stored jobs (of %d fetched)", len(top), len(rows))
    n = 0
    for _, row, posting in top:
        if not llm.providers or not await _llm_budget_ok(db):
            break
        # skip jobs already LLM-evaluated under the current schema
        # (heuristic "REVIEW" verdicts remain eligible for a real LLM pass)
        try:
            prev = json.loads(row.get("drafted_answers_json") or "{}")
            if (prev.get("fit") or {}).get("decision") in ("AUTO_APPLY", "SKIP"):
                continue
        except Exception:
            pass
        try:
            ev = await llm.evaluate_job(
                company=posting.company, title=posting.title,
                location=posting.location, ats_provider=posting.ats_provider,
                description=posting.description_raw,
                profile_text=profile.to_prompt_context(),
            )
            await _llm_budget_consume(db)
        except Exception as e:
            log.warning("re-eval LLM failed for job %s: %s", row.get("id"), e)
            continue
        await _route_evaluation(
            db, row["id"], posting, ev, True, apply_min,
            stats, new_pending, new_manual,
        )
        n += 1
        await asyncio.sleep(s.llm_call_delay_seconds)
    stats["reevaled"] = n
    log.info("re-evaluation done: %d jobs", n)


async def _send_digest(stats: dict, manual: list[dict], pending: list[dict]) -> None:
    """Telegram digest of jobs that need the human (manual portals + pending review)."""
    s = get_settings()
    if not (s.telegram_bot_token and s.admin_telegram_id):
        return
    if not manual and not pending:
        return
    lines = [f"🔍 Harvest done — {stats['scored']} scored, "
             f"{stats['auto_queued']} auto-queued, {stats['filtered']} filtered out"]
    if manual:
        lines.append(f"\n⚠️ {len(manual)} job(s) need manual apply (unsupported portal):")
        for j in manual[:8]:
            lines.append(f"• {j['c']} — {j['t'][:60]}\n  {j['u']}")
        if len(manual) > 8:
            lines.append(f"…and {len(manual) - 8} more on the dashboard")
    if pending:
        top = sorted(pending, key=lambda x: x["s"], reverse=True)[:5]
        lines.append("\n👀 Top pending review (heuristic-scored, not AI-verified):")
        for j in top:
            lines.append(f"• [{j['s']}] {j['c']} — {j['t'][:55]}\n  {j['u']}")
        if len(pending) > 5:
            lines.append(f"…{len(pending) - 5} more pending on the dashboard")
    text = "\n".join(lines)[:4000]
    try:
        import httpx
        async with httpx.AsyncClient(timeout=15) as client:
            await client.post(
                f"https://api.telegram.org/bot{s.telegram_bot_token}/sendMessage",
                json={"chat_id": s.admin_telegram_id, "text": text})
    except Exception as e:
        log.warning("digest send failed: %s", e)


def _relevance(posting: JobPosting, profile) -> int:
    """Cheap keyword-overlap score used only for ordering candidates."""
    import re

    skills = {s.lower() for s in profile.preferences.skills if len(s) > 2}
    roles = {r.lower() for r in profile.preferences.target_roles}
    fields = {f.lower() for f in getattr(profile.preferences, "target_fields", []) or []}
    hay = (f"{posting.title} {posting.location} {posting.description_raw[:4000]}" +
           (" " + posting.posted_at if getattr(posting, "posted_at", "") else "")).lower()
    hits = sum(1 for s in skills if s in hay)
    role_hits = sum(1 for r in roles if any(w in hay for w in r.split() if len(w) > 3))
    field_hits = sum(1 for f in fields if f in hay)
    score = hits * 3 + role_hits * 5 + field_hits * 4
    # prioritize early-career postings (internships, co-ops, new-grad) —
    # they are the candidate's strongest realistic channel
    if re.search(r"\b(intern|internship|co-?op|new[\s-]?grad|graduate|early[\s-]?career|junior|entry[\s-]?level)\b", posting.title, re.I):
        score += 12
    return score


async def _llm_budget_ok(db: Database) -> bool:
    from datetime import date

    today = date.today().isoformat()
    if await db.get_state("llm_calls_date", "") != today:
        await db.set_state("llm_calls_date", today)
        await db.set_state("llm_calls_count", "0")
    used = int(await db.get_state("llm_calls_count", "0") or 0)
    return used < get_settings().llm_daily_budget


async def _llm_budget_consume(db: Database) -> None:
    used = int(await db.get_state("llm_calls_count", "0") or 0) + 1
    await db.set_state("llm_calls_count", str(used))


async def _main() -> None:
    try:
        stats = await run_harvest()
        log.info("done: %s", stats)
        try:
            stats_path = Path(get_settings().log_dir) / "harvest_stats.json"
            stats_path.parent.mkdir(parents=True, exist_ok=True)
            stats_path.write_text(json.dumps(stats), encoding="utf-8")
        except Exception:
            pass
    except Exception as e:
        log.exception("harvester fatal")
        _alert_crash(e)
        raise


if __name__ == "__main__":
    asyncio.run(_main())
