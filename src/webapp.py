"""FastAPI dashboard backend for auto-job-agent.

Serves the web UI + JSON API:
  GET  /api/overview           dashboard stats
  GET  /api/jobs               list/filter jobs (?status=&q=&limit=)
  GET  /api/jobs/{id}          job detail incl. drafted answers
  POST /api/jobs/{id}/status   update status (e.g. mark OFFER, SKIPPED)
  GET  /api/profile            read profile.json
  PUT  /api/profile            write profile.json (validated)
  GET  /api/activity           tail of harvester/bot logs
  POST /api/harvest            trigger a harvest run
  POST /api/pause | /api/resume

Optional auth: set WEB_TOKEN in .env -> all /api/* require header X-Auth-Token.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from contextlib import asynccontextmanager

import aiosqlite
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from config import BASE_DIR, get_settings, load_profile
from database import Database, JOB_STATUSES

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("webapp")

WEB_DIR = BASE_DIR / "web"
ALLOWED_STATUS = JOB_STATUSES | {"OFFER", "REJECTED", "INTERVIEW"}


# ---------------- auth ----------------

def require_auth(x_auth_token: str | None = Header(default=None)) -> None:
    token = get_settings().web_token
    if token and x_auth_token != token:
        raise HTTPException(status_code=401, detail="invalid or missing X-Auth-Token")


# ---------------- app ----------------

@asynccontextmanager
async def lifespan(app: FastAPI):
    db = Database()
    await db.init()
    app.state.db = db
    yield


app = FastAPI(title="auto-job-agent dashboard", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)
app.mount("/screenshots", StaticFiles(directory=str(get_settings().screenshots_path), check_dir=False), name="shots")
app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")


def _db(request) -> Database:
    return request.app.state.db


async def _rows(db: Database, sql: str, args: tuple = ()) -> list[dict]:
    async with db.session() as conn:
        cur = await conn.execute(sql, args)
        return [dict(r) for r in await cur.fetchall()]


@app.get("/")
async def index():
    return FileResponse(WEB_DIR / "index.html")


@app.get("/api/overview", dependencies=[Depends(require_auth)])
async def overview(request: Request):
    db: Database = _db(request)
    status_counts = await db.status_counts()
    provider_counts = await db.provider_counts()
    s = get_settings()
    # last harvest timestamp
    last = await db.get_state("last_harvest", "")
    pending = await db.pending_jobs()
    return {
        "status_counts": status_counts,
        "provider_counts": provider_counts,
        "scraped_today": await db.discovered_today(),
        "pending_approvals": len(pending),
        "applied_today": await db.applied_today_count(),
        "max_applications_per_day": s.max_applications_per_day,
        "paused": await db.is_paused(),
        "dry_run": s.dry_run,
        "last_harvest": last,
        "llm_enabled": bool(__import__("llm.client", fromlist=["get_llm_client"]).get_llm_client().providers),
    }


@app.get("/api/jobs", dependencies=[Depends(require_auth)])
async def list_jobs(
    request: Request,
    status: str | None = Query(default=None),
    q: str | None = Query(default=None),
    provider: str | None = Query(default=None),
    limit: int = Query(default=100, le=500),
    offset: int = Query(default=0, ge=0),
):
    db: Database = _db(request)
    sql = "SELECT id, ats_provider, company, title, location, url, apply_url, match_score, match_reasoning, status, screenshot_path, created_at FROM jobs WHERE 1=1"
    args: list = []
    if status:
        sql += " AND status=?"
        args.append(status)
    if provider:
        sql += " AND ats_provider=?"
        args.append(provider)
    if q:
        sql += " AND (company LIKE ? OR title LIKE ? OR location LIKE ?)"
        args += [f"%{q}%"] * 3
    sql += " ORDER BY match_score DESC, created_at DESC LIMIT ? OFFSET ?"
    args += [limit, offset]
    return {"jobs": await _rows(db, sql, tuple(args))}


@app.get("/api/jobs/{job_id}", dependencies=[Depends(require_auth)])
async def job_detail(request: Request, job_id: int):
    db: Database = _db(request)
    job = await db.get_job(job_id)
    if not job:
        raise HTTPException(404, "job not found")
    try:
        job["drafted_answers"] = json.loads(job.get("drafted_answers_json") or "{}")
    except Exception:
        job["drafted_answers"] = {}
    job.pop("drafted_answers_json", None)
    job.pop("description_raw", None)  # keep payload small; add ?full=1 later if needed
    return job


@app.post("/api/jobs/{job_id}/apply", dependencies=[Depends(require_auth)])
async def enqueue_apply(request: Request, job_id: int):
    """Promote a job to AUTO_QUEUED so the worker applies to it."""
    db: Database = _db(request)
    job = await db.get_job(job_id)
    if not job:
        raise HTTPException(404, "job not found")
    if job.get("ats_provider") not in ("greenhouse", "lever", "ashby"):
        raise HTTPException(400, "auto-apply only supports greenhouse/lever/ashby")
    await db.set_status(job_id, "AUTO_QUEUED")
    return {"ok": True, "status": "AUTO_QUEUED"}


class StatusUpdate(BaseModel):
    status: str
    note: str | None = None


@app.post("/api/jobs/{job_id}/status", dependencies=[Depends(require_auth)])
async def update_status(request: Request, job_id: int, body: StatusUpdate):
    if body.status not in ALLOWED_STATUS:
        raise HTTPException(400, f"status must be one of {sorted(ALLOWED_STATUS)}")
    db: Database = _db(request)
    job = await db.get_job(job_id)
    if not job:
        raise HTTPException(404, "job not found")
    fields = {"status": body.status}
    if body.note:
        fields["error_log"] = body.note
    await db.update_job(job_id, **fields)
    return {"ok": True}


@app.get("/api/profile", dependencies=[Depends(require_auth)])
async def get_profile():
    return json.loads(get_settings().profile_abs_path.read_text(encoding="utf-8"))


@app.put("/api/profile", dependencies=[Depends(require_auth)])
async def put_profile(payload: dict):
    # validate against schema (extra keys preserved via extra=allow)
    from config import Profile

    try:
        Profile.model_validate(payload)
    except Exception as e:
        raise HTTPException(400, f"invalid profile: {e}")
    path = get_settings().profile_abs_path
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    # bust the lru_cache so next read picks up changes
    from config import load_profile

    load_profile.cache_clear()
    return {"ok": True}


@app.get("/api/activity", dependencies=[Depends(require_auth)])
async def activity(lines: int = Query(default=80, le=500)):
    out = {}
    for name in ("harvester", "bot", "webapp"):
        p = BASE_DIR / "logs" / f"{name}.log"
        if p.exists():
            data = p.read_text(encoding="utf-8", errors="replace").splitlines()
            out[name] = data[-lines:]
        else:
            out[name] = []
    return out


_harvest_lock = asyncio.Lock()


@app.post("/api/harvest", dependencies=[Depends(require_auth)])
async def trigger_harvest():
    if _harvest_lock.locked():
        return {"ok": False, "message": "harvest already running"}

    async def _run():
        async with _harvest_lock:
            try:
                from harvester_main import run_harvest

                stats = await run_harvest()
                db = Database()
                await db.set_state("last_harvest", __import__("datetime").datetime.now().isoformat())
                log.info("dashboard-triggered harvest: %s", stats)
            except Exception:
                log.exception("dashboard harvest failed")

    asyncio.create_task(_run())
    return {"ok": True, "message": "harvest started"}


@app.post("/api/pause", dependencies=[Depends(require_auth)])
async def pause(request: Request):
    await _db(request).set_paused(True)
    return {"ok": True, "paused": True}


@app.post("/api/resume", dependencies=[Depends(require_auth)])
async def resume(request: Request):
    await _db(request).set_paused(False)
    return {"ok": True, "paused": False}


@app.get("/api/health")
async def health():
    return {"ok": True}
