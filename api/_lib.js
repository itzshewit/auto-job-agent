/**
 * Shared helpers for auto-job-agent Vercel functions.
 * State lives in a PRIVATE git repo (DATA_REPO) via the GitHub API.
 *
 * Env: GH_PAT (repo scope), DATA_REPO, CODE_REPO, WEB_TOKEN
 */

export const GH_API = "https://api.github.com";
const CACHE_TTL_MS = 30_000;
const fileCache = new Map();

export function env() {
  return {
    pat: process.env.GH_PAT || "",
    dataRepo: process.env.DATA_REPO || "",
    codeRepo: process.env.CODE_REPO || "",
    token: process.env.WEB_TOKEN || "",
  };
}

export async function gh(path, { method = "GET", body } = {}) {
  const res = await fetch(`${GH_API}${path}`, {
    method,
    headers: {
      Authorization: `Bearer ${env().pat}`,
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

export async function readJson(path) {
  const hit = fileCache.get(path);
  if (hit && Date.now() - hit.ts < CACHE_TTL_MS) return hit.data;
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

export async function readRaw(path) {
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

export async function writeJson(path, data, message) {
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

export function send(res, status, obj) {
  res.status(status).json(obj);
}

export function authed(req) {
  const { token } = env();
  return !token || req.headers["x-auth-token"] === token;
}

export async function getJobs() {
  const data = await readJson("state/jobs.json");
  return data.jobs || [];
}
