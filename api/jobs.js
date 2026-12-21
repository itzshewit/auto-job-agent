import { send, authed, readJson, readRaw, writeJson, gh, env, getJobs } from "./_lib.js";

export default async function handler(req, res) {
  if (req.method === "GET") {
    if (!authed(req)) return send(res, 401, { error: "unauthorized" });
    try {
      const data = await readJson("state/jobs.json");
      let jobs = data.jobs || [];
      const sp = new URL(req.url, "https://x").searchParams;
      const status = sp.get("status");
      const provider = sp.get("provider");
      const q = (sp.get("q") || "").toLowerCase();
      if (status) jobs = jobs.filter((j) => j.status === status);
      if (provider) jobs = jobs.filter((j) => j.ats_provider === provider);
      if (q)
        jobs = jobs.filter((j) =>
          [j.company, j.title, j.location].some((f) =>
            (f || "").toLowerCase().includes(q)
          )
        );
      jobs = [...jobs].sort((a, b) => (b.match_score || 0) - (a.match_score || 0));
      const limit = Math.min(parseInt(sp.get("limit") || "100", 10), 500);
      const offset = parseInt(sp.get("offset") || "0", 10);
      return send(res, 200, { jobs: jobs.slice(offset, offset + limit) });
    } catch (e) {
      return send(res, 500, { error: String(e).slice(0, 300), jobs: [] });
    }
  }
  return send(res, 405, { error: "method not allowed" });
}
