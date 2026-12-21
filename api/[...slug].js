/**
 * Vercel serverless catch-all for /api/* — auto-job-agent dashboard backend.
 *
 * All persistent state lives in a PRIVATE git repo (DATA_REPO) so the public
 * code repo can run unlimited GitHub Actions minutes while personal data
 * (profile, job history, overrides) stays private.
 *
 * Env vars:
 *   GH_PAT       – GitHub PAT, classic, `repo` scope (read/write both repos)
 *   DATA_REPO    – "owner/name" of the private data repo
 *   CODE_REPO    – "owner/name" of the public code repo (workflow dispatch)
 *   WEB_TOKEN    – shared secret; clients send X-Auth-Token
 */

const GH_API = "https://api.github.com";
const CACHE_TTL_MS = 30_000;
const fileCache = new Map(); // path -> {sha, data, ts}

function env() {
  return {
    pat: process.env.GH_PAT || "",
    dataRepo: process.env.DATA_REPO || "",
    codeRepo: process.env.CODE_REPO || "",
    token: process.env.WEB_TOKEN || "",
  };
}

async function gh(path, { method = "GET", body } = {}) {
  const { pat } = env();
  const res = await fetch(`${GH_API}${path}`, {
    method,
    headers: {
      Authorization: `Bearer ${pat}`,
      Accept: "application/vnd.github+json",
      "X-GitHub-Api-Version": "2022-11-28",
      ...(body ? { "Content-Type": "application/json" } : {}),
    },
    body: body ? JSON.stringify(body) : undefined,
  });
  if (!res.ok) {
    const text = await res.text();
    throw new Error(`GitHub ${method} ${path} -> ${res.status}: ${text.slice(0, 300)}`);
  }
  return res.status === 204 ? null : res.json();
}

async function readJson(path) {
  const hit = fileCache.get(path);
  if (hit && Date.now() - hit.ts < CACHE_TTL_MS) return hit.data;
  // raw media type: works for files of any size (contents API inlines only <1MB)
  const res = await fetch(
    `${GH_API}/repos/${env().dataRepo}/contents/${path}`,
    {
      headers: {
        Authorization: `Bearer ${env().pat}`,
        Accept: "application/vnd.github.raw",
      },
    }
  );
  if (res.status === 404) throw new Error(`not found: ${path}`);
  if (!res.ok) throw new Error(`read ${path} -> ${res.status}`);
  const data = JSON.parse(await res.text());
  fileCache.set(path, { data, ts: Date.now() });
  return data;
}

async function readRaw(path) {
  const res = await fetch(
    `${GH_API}/repos/${env().dataRepo}/contents/${path}`,
    {
      headers: {
        Authorization: `Bearer ${env().pat}`,
        Accept: "application/vnd.github.raw",
      },
    }
  );
  if (!res.ok) throw new Error(`read ${path} -> ${res.status}`);
  return res.text();
}

async function writeJson(path, data, message) {
  const current = await gh(`/repos/${env().dataRepo}/contents/${path}`).catch(
    () => null
  );
  const body = {
    message,
    content: Buffer.from(JSON.stringify(data, null, 2)).toString("base64"),
  };
  if (current) body.sha = current.sha;
  const out = await gh(`/repos/${env().dataRepo}/contents/${path}`, {
    method: "PUT",
    body,
  });
  fileCache.delete(path);
  return out;
}

function send(res, status, obj) {
  res.status(status).json(obj);
}

function authed(req) {
  const { token } = env();
  return !token || req.headers["x-auth-token"] === token;
}

export default async function handler(req, res) {
  const { pathname, searchParams } = new URL(req.url, "https://x");
  const path = pathname.replace(/^\/api\/?/, "").replace(/\/+$/, "");
  const method = req.method;

  if (path === "health") return send(res, 200, { ok: true });
  if (!authed(req)) return send(res, 401, { error: "unauthorized" });

  try {
    // ---------- overview ----------
    if (method === "GET" && path === "overview") {
      const overview = await readJson("state/overview.json").catch(() => ({}));
      const lastRun = await readJson("state/last_run.json").catch(() => null);
      return send(res, 200, { ...overview, last_run: lastRun });
    }

    // ---------- jobs list ----------
    if (method === "GET" && path === "jobs") {
      const data = await readJson("state/jobs.json");
      let jobs = data.jobs || [];
      const status = searchParams.get("status");
      const provider = searchParams.get("provider");
      const q = (searchParams.get("q") || "").toLowerCase();
      if (status) jobs = jobs.filter((j) => j.status === status);
      if (provider) jobs = jobs.filter((j) => j.ats_provider === provider);
      if (q)
        jobs = jobs.filter((j) =>
          [j.company, j.title, j.location].some((f) =>
            (f || "").toLowerCase().includes(q)
          )
        );
      jobs.sort((a, b) => (b.match_score || 0) - (a.match_score || 0));
      const limit = Math.min(parseInt(searchParams.get("limit") || "100", 10), 500);
      const offset = parseInt(searchParams.get("offset") || "0", 10);
      return send(res, 200, { jobs: jobs.slice(offset, offset + limit) });
    }

    // ---------- single job ----------
    let m = path.match(/^jobs\/(\d+)$/);
    if (method === "GET" && m) {
      const data = await readJson("state/jobs.json");
      const job = (data.jobs || []).find((j) => j.id === Number(m[1]));
      if (!job) return send(res, 404, { error: "job not found" });
      return send(res, 200, job);
    }

    // ---------- job status update ----------
    m = path.match(/^jobs\/(\d+)\/status$/);
    if (method === "POST" && m) {
      const { status, note } = req.body || {};
      const overrides = await readJson("state/overrides.json").catch(() => ({}));
      overrides[m[1]] = { status, note: note || null, at: new Date().toISOString() };
      await writeJson("state/overrides.json", overrides, `dashboard: job ${m[1]} -> ${status}`);
      return send(res, 200, { ok: true });
    }

    // ---------- enqueue apply ----------
    m = path.match(/^jobs\/(\d+)\/apply$/);
    if (method === "POST" && m) {
      const overrides = await readJson("state/overrides.json").catch(() => ({}));
      overrides[m[1]] = { status: "AUTO_QUEUED", at: new Date().toISOString() };
      await writeJson("state/overrides.json", overrides, `dashboard: apply job ${m[1]}`);
      // kick a pipeline run so the apply happens on the next cycle, not 4h later
      try {
        await gh(`/repos/${env().codeRepo}/actions/workflows/job-agent.yml/dispatches`, {
          method: "POST",
          body: { ref: "main" },
        });
      } catch (e) {
        console.error("dispatch failed:", e);
      }
      return send(res, 200, { ok: true, status: "AUTO_QUEUED" });
    }

    // ---------- profile ----------
    if (method === "GET" && path === "profile") {
      const raw = await readRaw("config/profile.json");
      return send(res, 200, JSON.parse(raw));
    }
    if (method === "PUT" && path === "profile") {
      const profile = req.body;
      if (!profile || typeof profile !== "object")
        return send(res, 400, { error: "invalid profile" });
      // light validation: require personal + preferences objects
      if (!profile.personal || !profile.preferences)
        return send(res, 400, { error: "profile missing personal/preferences" });
      await writeJson("config/profile.json", profile, "dashboard: profile update");
      return send(res, 200, { ok: true });
    }

    // ---------- activity ----------
    if (method === "GET" && path === "activity") {
      const lastRun = await readJson("state/last_run.json").catch(() => null);
      return send(res, 200, lastRun?.logs || { harvester: [], apply_runner: [], bot: [] });
    }

    // ---------- controls ----------
    if (method === "GET" && path === "controls") {
      const controls = await readJson("state/controls.json").catch(() => ({}));
      return send(res, 200, controls);
    }
    m = path.match(/^(pause|resume)$/);
    if (method === "POST" && m) {
      const controls = await readJson("state/controls.json").catch(() => ({}));
      controls.paused = m[1] === "pause";
      controls.at = new Date().toISOString();
      await writeJson("state/controls.json", controls, `dashboard: ${m[1]}`);
      return send(res, 200, { ok: true, paused: controls.paused });
    }

    // ---------- trigger harvest ----------
    if (method === "POST" && path === "harvest") {
      const { codeRepo } = env();
      await gh(`/repos/${codeRepo}/actions/workflows/job-agent.yml/dispatches`, {
        method: "POST",
        body: { ref: "main" },
      });
      return send(res, 200, { ok: true, message: "harvest triggered" });
    }

    return send(res, 404, { error: "not found" });
  } catch (e) {
    console.error("api error:", e);
    return send(res, 500, { error: String(e).slice(0, 500) });
  }
}
