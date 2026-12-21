# auto-job-agent

Autonomous 24/7 job search & auto-apply agent. Runs on a headless Ubuntu VM
(e.g. Oracle Cloud Always Free) with two systemd-managed processes:

- **Harvester** (`job-harvester.timer`, every 3h): scrapes official ATS JSON APIs
  (Greenhouse, Lever, Ashby) + remote job RSS feeds, dedupes in SQLite, applies
  deterministic eligibility filters, scores jobs with an LLM (Gemini → Groq
  fallback), drafts tailored answers, and queues/approves per tier.
- **Bot** (`job-bot.service`, 24/7): aiogram v3 Telegram controller restricted to
  your admin ID. Receives job cards with screenshots and inline buttons, and runs
  the Playwright apply engine.

## Tiered autonomy

| Score | Portal | Behaviour |
|-------|--------|-----------|
| ≥ 90 | Greenhouse / Lever / Ashby | Auto-filled & submitted via headless Chromium; Telegram receipt + screenshot |
| 75–89 or essay questions | Supported ATS | Pre-filled to submit screen → Telegram approval (`✅ Submit`, `🔄 Redraft`, `❌ Skip`) |
| Any | Workday / Taleo / iCIMS / unknown | Scored + summarized → Telegram with apply link & drafted answers |

Hard blockers (seniority, geo-locks, clearance, no-sponsorship non-remote) are
rejected by a deterministic regex filter *before* any LLM call.

## Quick start (Ubuntu 22.04/24.04)

```bash
# 1. Clone / copy repo to the server, then:
sudo bash deploy/install.sh

# 2. Configure secrets
nano /opt/auto-job-agent/.env            # Telegram token, admin ID, LLM keys
nano /opt/auto-job-agent/config/profile.json  # your real details
cp config/resume.example.pdf config/resume.pdf # replace with your real PDF

# 3. Restart services
sudo systemctl restart job-bot job-harvester.service
```

### Telegram setup

1. Message [@BotFather](https://t.me/BotFather) → `/newbot` → copy token into `.env`.
2. Get your user ID via [@userinfobot](https://t.me/userinfobot) → set `ADMIN_TELEGRAM_ID`.

### LLM keys (free tier)

- **Gemini**: [aistudio.google.com](https://aistudio.google.com) → API key (`gemini-3.1-flash-lite`).
- **Groq**: [console.groq.com](https://console.groq.com) → API key (`llama-3.3-70b-versatile`).

Either one works; both configured = automatic fallback on HTTP 429.

## Local development & tests

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
playwright install chromium
cp .env.example .env && cp config/profile.example.json config/profile.json
pytest -v
```

### Dry-run mode

Set `DRY_RUN=true` in `.env` — the engine fills every field, uploads the resume,
captures a full-page screenshot, and **never clicks submit**. Use it to validate
end-to-end before going live.

## Repository layout

```
config/            profile.json (candidate data), search_targets.json (ATS slugs/feeds)
src/
  config.py        pydantic-settings + Profile model
  database.py      async SQLite (WAL) — jobs, ats_sources, system_state
  llm/             Gemini+Groq client with fallback, structured Pydantic outputs
  scrapers/        greenhouse, lever, ashby, rss_boards, discovery (DDG dorks)
  filters/         deterministic rule_filter.py pre-LLM gate
  applier/         Playwright engine, form_analyzer, per-ATS handlers
  bot/             aiogram commands, callbacks, notifications
  harvester_main.py  scheduled pipeline entrypoint
  bot_main.py        24/7 bot + apply-queue worker entrypoint
deploy/            systemd units, logrotate, install.sh
tests/             pytest suite (filters, db, scrapers, form analyzer)
```

## Serverless cloud deployment ($0, no PC/phone/card)

The agent also runs fully autonomously on **GitHub Actions + Vercel** — no
server, no credit card, no always-on machine:

- `.github/workflows/job-agent.yml` — every 4h (and on demand): restores the
  cached `jobs.db`, harvests → filters → Gemini-scores → auto-applies via
  Playwright → sends Telegram receipts → exports dashboard JSON → commits
  state back to the private data repo.
- `src/apply_runner.py` — headless apply worker (no bot polling needed).
- `src/state_sync.py` — SQLite ↔ git-backed JSON bridge.
- `api/[...slug].js` + `vercel.json` — dashboard backend on Vercel free tier;
  reads/writes the private `job-agent-data` repo via the GitHub API.

Required GitHub secrets (repo → Settings → Secrets → Actions):
`GH_PAT`, `DATA_REPO`, `TELEGRAM_BOT_TOKEN`, `ADMIN_TELEGRAM_ID`,
`GEMINI_API_KEY`, `WEB_TOKEN`.

Vercel env vars: `GH_PAT`, `DATA_REPO`, `CODE_REPO`, `WEB_TOKEN`.

## Web dashboard

A live dashboard is included (`src/webapp.py` + `web/index.html`, FastAPI + vanilla JS, zero build step, $0).

- **Dashboard** — scrape counts, pending approvals, daily apply cap, pause state
- **Jobs** — full pipeline table with status/ATS/search filters, match scores, reasoning, screenshots, form-answer drafts
- **Applied / Offers** — track submissions; mark jobs as `INTERVIEW` or `OFFER`
- **Profile** — edit everything the agent knows about you (personal info, skills, target roles, experience, compliance answers). Saved to `config/profile.json`, picked up on next run
- **Activity** — live log tail, "Run harvest now" button, pause/resume

Run locally: `.venv/bin/python -m uvicorn webapp:app --app-dir src --port 8000`
On the server it runs as `job-web.service` (binds 127.0.0.1 — reach it via
`ssh -L 8000:localhost:8000 user@server` or put it behind Caddy/nginx).
Set `WEB_TOKEN` in `.env` to require an auth token in the dashboard.

## Commands (Telegram)

`/start` `/status` `/stats` `/scan` `/pause` `/resume`

## Safety notes

- Never scrapes LinkedIn/Indeed — only official ATS APIs and remote RSS feeds.
- CAPTCHA/Cloudflare detection → screenshot + `MANUAL_ONLY` + Telegram alert
  instead of retry loops.
- `async with async_playwright()` per job → zero zombie Chromium processes.
- Daily application cap (`max_applications_per_day`) enforced in `system_state`.
- All LLM prompts constrain answers to facts in `profile.json` — no fabricated
  employers, degrees, or work authorizations.
