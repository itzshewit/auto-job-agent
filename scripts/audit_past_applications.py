"""One-time audit of past APPLIED submissions against the tightened rules.

Flags applications that should not have been submitted (senior titles,
3+ years experience requirements, geo-locked roles, low scores) and drafts
polite withdrawal emails for the ones that clearly warrant it.

Usage:
    python scripts/audit_past_applications.py [--write-emails]
"""

from __future__ import annotations

import asyncio
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from database import Database  # noqa: E402

SENIOR_TITLE_RE = re.compile(
    r"\b(senior|sr\.?|staff|principal|lead|manager|director|vp|head of|"
    r"\biii\b|\biv\b|architect)\b", re.IGNORECASE)
YOE_RE = re.compile(r"\b([3-9]|[1-9]\d)\+?\s*(?:years?|yrs?)\b", re.IGNORECASE)
GEO_LOCK_RE = re.compile(
    r"(us citizens only|u\.s\. citizens only|must (?:be|reside|live) in the (?:us|u\.s\.|united states|uk|europe)|"
    r"no visa sponsorship|security clearance|us persons only|"
    r"authorized to work in the (?:us|u\.s\.|uk|eu) without)", re.IGNORECASE)

WITHDRAW_TEMPLATE = """Subject: Withdrawal of Application — {title} at {company}

Dear {company} Hiring Team,

I recently submitted an application for the {title} position but, upon
further review of the role requirements, I realize my experience level does
not align with what the position calls for. To respect your team's time and
ensure a fair process for all candidates, I would like to formally withdraw
my application.

I remain very interested in {company} and would welcome consideration for
any entry-level or new-grad engineering roles that better match my profile.
Thank you for your understanding.

Best regards,
[Your Name]
[shewit / contact email]
"""


def audit_job(row: dict) -> list[str]:
    """Return list of violation codes for an applied job row."""
    flags = []
    title = row.get("title") or ""
    desc = row.get("description_raw") or ""
    score = row.get("match_score") or 0
    text = f"{title}\n{desc[:6000]}"

    if SENIOR_TITLE_RE.search(title):
        flags.append("SENIOR_TITLE")
    if GEO_LOCK_RE.search(text):
        flags.append("GEO_LOCK")
    m = YOE_RE.search(text)
    if m and int(m.group(1)) >= 3:
        flags.append(f"YOE_{m.group(0).strip()}")
    if score and score < 70:
        flags.append(f"LOW_SCORE_{score}")
    return flags


async def main(write_emails: bool) -> None:
    db = Database()
    await db.init()
    async with db.session() as conn:
        cur = await conn.execute(
            "SELECT id, company, title, location, url, apply_url, match_score, "
            "status, created_at, description_raw FROM jobs "
            "WHERE status IN ('APPLIED','INTERVIEW','OFFER') ORDER BY id"
        )
        rows = [dict(r) for r in await cur.fetchall()]

    flagged, clean = [], []
    for r in rows:
        flags = audit_job(r)
        (flagged if flags else clean).append((r, flags))

    print(f"\n=== APPLICATION AUDIT: {len(rows)} rows ===")
    print(f"clean: {len(clean)}   flagged: {len(flagged)}\n")
    for r, flags in flagged:
        print(f"  [{r['status']}] id={r['id']} score={r.get('match_score')} "
              f"{r['company']} — {r['title']}")
        print(f"      flags: {', '.join(flags)}")
        print(f"      url: {r.get('apply_url') or r.get('url')}")

    if write_emails and flagged:
        out = Path("audit_withdrawals")
        out.mkdir(exist_ok=True)
        for r, flags in flagged:
            # only draft withdrawals for APPLIED (not interviews/offers)
            if r["status"] != "APPLIED":
                continue
            fn = out / f"{r['id']}_{re.sub(r'[^A-Za-z0-9]+', '_', r['company'])[:40]}.txt"
            fn.write_text(WITHDRAW_TEMPLATE.format(
                company=r["company"], title=r["title"]), encoding="utf-8")
        print(f"\nwrote withdrawal drafts to {out}/ — review before sending")
    elif flagged:
        print("\n(re-run with --write-emails to draft withdrawal emails)")


if __name__ == "__main__":
    asyncio.run(main("--write-emails" in sys.argv))
