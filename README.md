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

- **Gemini**: [aistudio.google.com](https://aistudio.google.com) → API key (`gemini-2.5-flash`).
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
