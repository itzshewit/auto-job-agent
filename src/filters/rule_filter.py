"""Deterministic pre-LLM filter enforcing hard eligibility constraints.

Policy (user requirements):
- Prefer remote roles open to Ethiopia; permit onsite roles only when the
  posting explicitly offers visa sponsorship AND relocation.
- Reject geo-pinned roles, citizenship requirements, and roles demanding
  existing work authorization or a visa before sponsorship.
- Reject seniority far above candidate level.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from config import get_settings

if TYPE_CHECKING:
    from ..scrapers.base import JobPosting

# Seniority / level blockers
SENIORITY_BLOCKERS = re.compile(
    r"\b(senior|sr\.?|staff|principal|lead|leader|manager|director|vp|vice president|"
    r"head of|chief|iii|iv|distinguished|architect)\b",
    re.I,
)

# --- hard geo / authorization blockers ---
HARD_BLOCKERS = [
    (re.compile(r"\b(us|u\.s\.|united states|usa)\s+citizens?\s+only\b", re.I), "US citizens only"),
    (re.compile(r"\b(eu|uk|us|australia|canada)\s+citizens?\s+only\b", re.I), "citizenship restriction"),
    (re.compile(r"\bmust\s+(be\s+)?(located|reside|residing|based)\s+in\s+(the\s+)?(us|united states|usa|uk|united kingdom|canada|australia|germany|france|netherlands|spain|poland|ireland|singapore|japan|india|brazil|mexico)\b", re.I), "must reside in specific country"),
    (re.compile(r"\bactive\s+(security\s+)?clearance\b|\bts/sci\b|\bsecret\s+clearance\b|\bpublic\s+trust\b", re.I), "security clearance required"),
    (re.compile(r"\bw-?2\s+(employee|only)\b|\b1099\s+only\b", re.I), "US tax status (W2/1099) only"),
    # must already hold authorization — candidate does not
    (re.compile(r"\b(legally\s+)?(authorized|authorised|eligible)\s+to\s+work\s+(in|within|for)\b", re.I), "existing work authorization required"),
    (re.compile(r"\b(valid\s+)?(us|uk|eu| canadian|australian)?\s*(work\s+)?(visa|permit|authorization|right to work)\s+(in\s+)?(the\s+)?(us|usa|uk|united kingdom|eu|european union|canada|australia)\b", re.I), "country work permit required"),
    (re.compile(r"\b(must\s+(have|hold)|required\s+to\s+(have|hold)|need(s|ed)?\s+to\s+(have|hold))\b[^.\n]{0,60}\b(visa|permit|work\s+authorization|citizenship|green\s*card|pr\b)", re.I), "must already hold visa/permit/citizenship"),
    (re.compile(r"\b(us|usa|uk|eu)\s+(person|national|permanent\s+resident)\b", re.I), "US/UK/EU person required"),
    (re.compile(r"\bsponsorship\s+is\s+(not|un)\s?available\b|\bno\s+(visa\s+)?sponsorship\b|\bsponsorship\s+not\s+(available|provided|offered|possible)\b", re.I), "no visa sponsorship"),
    (re.compile(r"\bunable\s+to\s+(provide|offer|sponsor)\b.{0,40}\b(visa|sponsor|relocation|work\s+permit)", re.I), "no visa/relocation support"),
    (re.compile(r"\bon-?site\s+(in|at|only|required)\b|\bin-?office\s+(in|at|only|required)\b", re.I), "explicit on-site requirement"),
]

# Signals a job is genuinely remote-friendly
REMOTE_OK = re.compile(
    r"\b(remote|anywhere|worldwide|global|distributed|work\s+from\s+anywhere|"
    r"work\s+from\s+home|wfh|digital\s+nomad|emea|apac|latam|"
    r"all\s+time\s?zones|any\s+time\s?zone|utc\+?\d|follow\s+your\s+own\s+hours)\b",
    re.I,
)

ON_SITE_HINT = re.compile(
    r"\b(on-?site|in-?office|hybrid|must\s+commute|relocat\w+\s+to|office[- ]based)\b", re.I
)

# location values that mean "anywhere"
REMOTE_LOC = re.compile(
    r"\b(remote|anywhere|worldwide|global|distributed|wfh|virtual|earth|"
    r"international|all\s+locations|emea|apac)\b", re.I
)

# country/city/region names that indicate geo-pinning when NOT remote.
# Candidate is in Ethiopia: ANY specific place pin ("Pakistan - Remote",
# "Remote US", "Greece", "APAC") disqualifies — only worldwide/global/EMEA
# remote or visa-sponsored relocation is acceptable.
_GEO_PLACES = (
    # north america
    r"united states|usa|\bus\b|u\.s\.|north america|washington( d\.?c\.?)?|"
    r"tysons|arlington|reston|new york|san francisco|austin|seattle|boston|"
    r"chicago|los angeles|atlanta|denver|miami|portland|san diego|san jose|"
    r"toronto|vancouver|montreal|ottawa|canada|mexico|guadalajara|monterrey|"
    r"costa rica|panama|puerto rico|dominican republic|guatemala",
    # latin america
    r"brazil|argentina|colombia|chile|peru|uruguay|paraguay|bolivia|ecuador|"
    r"latin america|south america",
    # europe
    r"europe|\beu\b|uk|united kingdom|britain|england|scotland|wales|london|berlin|"
    r"paris|amsterdam|dublin|warsaw|krakow|lisbon|madrid|barcelona|stockholm|"
    r"oslo|copenhagen|helsinki|zurich|geneva|munich|hamburg|frankfurt|rome|"
    r"milan|germany|france|netherlands|holland|spain|poland|ireland|italy|"
    r"portugal|greece|austria|belgium|switzerland|denmark|sweden|norway|"
    r"finland|ukraine|russia|romania|bulgaria|hungary|czech|serbia|croatia|"
    r"estonia|latvia|lithuania|slovakia|slovenia|albania|georgia|armenia|"
    r"azerbaijan|cyprus|malta|iceland|luxembourg|monaco|gibraltar|"
    r"tel\s*aviv|israel",
    # middle east
    r"middle east|dubai|abu\s*dhabi|riyadh|saudi|qatar|bahrain|kuwait|oman|"
    r"jordan|lebanon|iraq|iran|turkey|türkiye|egypt|cairo|morocco|tunisia|"
    r"algeria|ghana|nigeria|kenya|lagos|nairobi|accra|cape\s*town|"
    r"south africa",
    # asia-pacific
    r"apac|asia|singapore|tokyo|sydney|melbourne|bangalore|bengaluru|"
    r"hyderabad|mumbai|delhi|india|pakistan|bangladesh|sri lanka|nepal|"
    r"philippines|manila|vietnam|hanoi|ho chi minh|indonesia|jakarta|"
    r"thailand|bangkok|malaysia|kuala lumpur|hong kong|taiwan|taipei|"
    r"south korea|seoul|north korea|japan|china|beijing|shanghai|"
    r"new zealand|auckland|australia",
)
_GEO_PLACE_SRC = "|".join(_GEO_PLACES)
GEO_PIN_LOCATION = re.compile(r"\b(" + _GEO_PLACE_SRC + r")\b", re.I)

# description-level geo pins: phrases that tie a REMOTE role to specific
# countries ("remote within Pakistan", "US-based remote", "must be based in
# Germany"). Location-field pins are handled separately; these catch jobs
# whose location field is vague ("Remote") but the description geo-locks.
DESC_GEO_PIN_RES = [
    re.compile(r"\bremote\s+(?:within|in|across|limited\s+to|restricted\s+to|only\s+open\s+to|available\s+in)\s+(?:the\s+|any\s+of\s+)?(?:" + _GEO_PLACE_SRC + r")\b", re.I),
    re.compile(r"\b(?:" + _GEO_PLACE_SRC + r")\s*[-–—(]?\s*(?:based\s+)?remote\b", re.I),
    re.compile(r"\b(?:must|needs?\s+to|required\s+to|only|exclusively)\s+(?:be\s+|reside\s+|residing\s+|located\s+|based\s+|situated\s+|hire|hiring|considering|eligible)\b[^.\n]{0,60}\b(?:" + _GEO_PLACE_SRC + r")\b", re.I),
    # residency phrasing only — "our HQ is based in X" must NOT trip this
    re.compile(r"\b(?:reside|residing|live|living|residency)\s+(?:in|within)\s+(?:the\s+)?(?:" + _GEO_PLACE_SRC + r")\b", re.I),
    re.compile(r"\b(?:role|position|job|opening|opportunity)\s+is\s+(?:located|based|situated)\s+in\s+(?:the\s+)?(?:" + _GEO_PLACE_SRC + r")\b", re.I),
]

# obvious spam / scam / non-job patterns
SPAM_RE = re.compile(
    r"\b(earn\s+\$|make\s+money\s+fast|work\s+from\s+home\s+no\s+experience\s+needed|"
    r"crypto\s+airdrop|nft\s+migration|onlyfans|adult\s+content|click\s+here\s+to\s+earn|"
    r"paid\s+training|pay\s+to\s+apply|application\s+fee|processing\s+fee|"
    r"whatsapp\s+(me\s+)?(at|on)|telegram\s+(me\s+)?(at|on)|dm\s+me\s+to\s+apply|"
    r"commission[\s-]?only|no\s+experience\s+needed.{0,30}(earn|\$|money)|"
    r" Guaranteed\s|risk[\s-]?free\s+(income|profit)|passive\s+income|"
    r"buy\s+(your|the)\s+equipment|send\s+(a\s+)?check|"
    r"cryptocurrency\s+(payment|deposit)|wallet\s+address|"
    r"password|authentication\s+code|one[ -]?time\s+code)\b",
    re.I,
)

# titles in fields completely unrelated to software/tech — instant reject
# (checked against the TITLE only; "customer support engineer" stays allowed
# because it contains a tech keyword checked below)
OFF_FIELD_TITLE = re.compile(
    r"\b(sales|account\s+executive|business\s+development|marketing|"
    r"content\s+writer|copywriter|seo\s+specialist|social\s+media|"
    r"recruiter|talent\s+acquisition|hr\s+generalist|people\s+(ops|partner|operations)|"
    r"office\s+manager|executive\s+assistant|administrative|receptionist|"
    r"accountant|accounting|finance|financial\s+analyst|auditor|"
    r"nurse|medical|clinical|therapist|pharmacist|doctor|physician|"
    r"teacher|professor|tutor|instructor|lecturer|"
    r"driver|delivery|warehouse|logistics\s+coordinator|"
    r"retail|cashier|barista|chef|cook|waiter|hospitality|"
    r"lawyer|attorney|paralegal|legal|compliance\s+officer|"
    r"insurance|real\s+estate|realtor|mortgage|loan\s+officer|"
    r"fashion|makeup\s+artist|photographer|videographer|"
    r"hrbp|payroll|benefits\s+specialist|office\s+coordinator|"
    r"customer\s+service\s+(rep|agent|associate)|call\s+center|"
    r"product\s+(manager|owner|designer)|product\s+management|"
    r"program\s+manager|project\s+manager|scrum\s+master|business\s+analyst|"
    r"ux\s+designer|ui\s+designer|graphic\s+designer|visual\s+designer)\b",
    re.I,
)

# tech keywords that rescue a borderline title (e.g. "Technical Support Engineer").
# NOTE: seniority/level words (intern, junior, associate, ...) are deliberately
# NOT tech signals — "Product Marketing Associate" must not be rescued by the
# word "Associate".
TECH_TITLE = re.compile(
    r"\b(engineer|developer|programmer|software|web|mobile|android|ios|"
    r"backend|front[\s-]?end|full[\s-]?stack|devops|sre|qa|quality\s+assurance|"
    r"security|data\s+(engineer|scientist|analyst)|ml|machine\s+learning|"
    r"ai|artificial\s+intelligence|cloud|infrastructure|platform|"
    r"api|database|db|sql|automation|script|technical|it\s|ict|"
    r"support\s+engineer|solutions?\s+engineer|firmware|embedded|"
    r"blockchain|crypto|game\s+dev|unity|unreal|ar/vr)\b",
    re.I,
)

# roles demanding more years of experience than an early-career candidate has
YEARS_REQ_RE = re.compile(
    r"(must|requires?|minimum(?:\s+of)?|at\s+least|need(?:s|ed)?)\s*"
    r"(have|hold|with|a\s+minimum\s+of)?\s*(\d{1,2})\s*\+?\s*years?"
    r"[^.\n]{0,40}(experience|exp\b|professional)",
    re.I,
)

# soft phrasing that still signals a senior-level ask
YEARS_SOFT_RE = re.compile(
    r"(\d{1,2})\s*\+?\s*years?\s+(?:of\s+)?(?:[a-z][\w-]*\s+){0,3}experience\b",
    re.I,
)


# aggregator providers repost dead/stale listings far more often than
# first-party ATS boards — they get a tighter freshness window
AGGREGATOR_PROVIDERS = {"rss", "github_career_list"}
ATS_STALE_DAYS = 35  # first-party boards: evergreen reqs stay open for weeks


@dataclass
class FilterResult:
    passed: bool
    reasons: list[str]
    codes: list[str] = field(default_factory=list)


# machine-readable rejection codes persisted for funnel analytics
REJECT_SPAM = "REJECT_SPAM"
REJECT_THIN = "REJECT_THIN"
REJECT_URL = "REJECT_URL"
REJECT_SENIORITY = "REJECT_SENIORITY"
REJECT_FIELD = "REJECT_FIELD"
REJECT_STALE = "REJECT_STALE"
REJECT_YOE = "REJECT_YOE"
REJECT_GEO = "REJECT_GEO"


def _get(job: "JobPosting | dict", key: str) -> str:
    if isinstance(job, dict):
        return str(job.get(key) or "")
    return str(getattr(job, key, "") or "")


class RuleFilter:
    """Cheap deterministic gate run before spending LLM tokens."""

    def evaluate(self, job: "JobPosting | dict") -> FilterResult:
        title = _get(job, "title")
        location = _get(job, "location")
        description = _get(job, "description_raw")
        url = _get(job, "url") or _get(job, "apply_url")
        provider = (_get(job, "ats_provider") or "").lower()
        reasons: list[str] = []
        codes: list[str] = []

        def reject(code: str, reason: str) -> None:
            codes.append(code)
            reasons.append(reason)

        text_all = f"{title}\n{location}\n{description[:8000]}"

        # --- spam ---
        if SPAM_RE.search(text_all):
            reject(REJECT_SPAM, "spam/non-job pattern")

        # --- missing essentials ---
        # curated GitHub career lists carry only row-level info (title/company/
        # location/apply link) — accept a shorter synthesized description there
        tags = getattr(job, "tags", None)
        if tags is None and isinstance(job, dict):
            tags = job.get("tags") or []
        min_desc = 40 if "github_career_list" in (tags or []) else 200
        if not title.strip() or len(description.strip()) < min_desc:
            reject(REJECT_THIN, "missing title or substantive description")
        if not url.startswith(("http://", "https://")):
            reject(REJECT_URL, "no valid apply URL")

        # --- Stage A: title/department hard gate ---
        m = SENIORITY_BLOCKERS.search(title)
        if m:
            reject(REJECT_SENIORITY, f"seniority blocker in title: '{m.group(0)}'")
        if OFF_FIELD_TITLE.search(title) and not TECH_TITLE.search(title):
            reject(REJECT_FIELD, "off-field role (not software/tech)")

        # --- freshness: reject stale postings when the ATS exposes a date ---
        # Aggregators (RSS feeds, career-list imports) get a tight 72h window —
        # they repost dead listings constantly. First-party ATS boards keep a
        # 35-day window because evergreen reqs legitimately stay open for weeks.
        posted = _get(job, "posted_at")
        if posted:
            try:
                from datetime import datetime, timezone
                dt = datetime.fromisoformat(posted.replace("Z", "+00:00"))
                age_days = (datetime.now(timezone.utc) - dt).days
                if provider in AGGREGATOR_PROVIDERS:
                    max_days = get_settings().aggregator_freshness_hours / 24.0
                    if age_days > max_days:
                        reject(REJECT_STALE,
                               f"stale aggregator posting ({age_days:.1f} days old, "
                               f"limit {get_settings().aggregator_freshness_hours}h)")
                elif age_days > ATS_STALE_DAYS:
                    reject(REJECT_STALE, f"stale posting ({age_days} days old)")
            except Exception:
                pass

        # --- Stage B: experience-level gate (~1yr candidate, graduating 2027) ---
        for m in YEARS_REQ_RE.finditer(text_all):
            try:
                yrs = int(m.group(3))
            except (IndexError, ValueError):
                continue
            if yrs >= 3:
                reject(REJECT_YOE, f"requires {yrs}+ years experience")
                break
        if not any(REJECT_YOE in c for c in codes):
            for m in YEARS_SOFT_RE.finditer(description[:6000]):
                try:
                    yrs = int(m.group(1))
                except (IndexError, ValueError):
                    continue
                if yrs >= 4:
                    reject(REJECT_YOE, f"asks for {yrs}+ years experience")
                    break

        # Determine remote signals before evaluating sponsorship language:
        # absence of a visa program does not matter for a global contractor role.
        loc_remote = bool(REMOTE_LOC.search(location))
        desc_remote = bool(REMOTE_OK.search(description[:6000]))

        # --- hard geo/auth blockers anywhere in posting ---
        for pattern, label in HARD_BLOCKERS:
            # Sponsorship is irrelevant to a genuinely worldwide remote
            # contractor role. It remains a blocker for country-pinned and
            # onsite roles, where the candidate needs a right to work.
            if label.startswith("no visa") and (loc_remote or desc_remote) and not GEO_PIN_LOCATION.search(location):
                continue
            if pattern.search(text_all):
                reject(REJECT_GEO, f"geo/authorization blocker: {label}")

        # --- geographical eligibility ---
        # negation guard: "we do NOT offer visa sponsorship or relocation"
        # must not count as an offer — the bare keyword regexes match the
        # negated clause otherwise
        sponsorship_denied = bool(re.search(
            r"\b(do|does|did)\s+not\s+(offer|provide|sponsor)|\bdon'?t\s+(offer|provide|sponsor)|"
            r"\bno\s+(visa\s+)?sponsorship\b|\bsponsorship\s+(is\s+)?not\s+(available|offered|provided|possible)\b|"
            r"\bunable\s+to\s+(offer|provide|sponsor)|\bcannot\s+(offer|provide|sponsor)|"
            r"\bnot\s+(able|eligible)\s+to\s+sponsor",
            description[:6000], re.I))
        sponsorship = bool(re.search(
            r"\b(visa\s+sponsorship|work\s+permit\s+sponsorship|"
            r"we\s+sponsor\s+visas?|sponsorship\s+(is\s+)?available|"
            r"offer(s|ing)?\s+visa\s+sponsorship)\b", description, re.I
        )) and not sponsorship_denied
        relocation = bool(re.search(
            r"\b(relocation\s+(assistance|support|package)|relocation\s+provided|"
            r"we\s+(offer|provide)\s+relocation)\b",
            description, re.I,
        )) and not sponsorship_denied
        visa_relocation = sponsorship and relocation
        if not (loc_remote or desc_remote) and not visa_relocation:
            reject(REJECT_GEO, "not remote and lacks explicit visa sponsorship plus relocation")
        # geo-pinned location: "Remote - United States" style is NOT global remote.
        # normalize dashes so "Remote-United-States" and "US-Remote" both match
        loc_norm = re.sub(r"[-–—]", " ", location.strip())
        if GEO_PIN_LOCATION.search(loc_norm) and not visa_relocation and not re.search(
            r"worldwide|anywhere|global|distributed|all\s+locations|work\s+from\s+anywhere|emea", loc_norm, re.I
        ):
            reject(REJECT_GEO, "location is geo-pinned (onsite/hybrid or country-restricted remote)")
        # description-level country locks on "remote" postings
        # ("remote within Pakistan", "US-based remote", "must be based in X")
        for pat in DESC_GEO_PIN_RES:
            m = pat.search(description[:8000])
            if m and not visa_relocation:
                reject(REJECT_GEO, f"remote role geo-locked: '{m.group(0)[:60]}'")
                break
        if ON_SITE_HINT.search(location) and not loc_remote and not visa_relocation:
            reject(REJECT_GEO, "on-site/hybrid location without explicit visa sponsorship plus relocation")

        reasons = list(dict.fromkeys(reasons))
        return FilterResult(passed=not reasons, reasons=reasons, codes=codes)
