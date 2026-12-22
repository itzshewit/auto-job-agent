import { send, authed, readJson, readRaw, writeJson, gh, env } from "./_lib.js";

export default async function handler(req, res) {
  const { pathname, searchParams } = new URL(req.url, "https://x");
  const path = pathname.replace(/^\/api\/?/, "").replace(/\/+$/, "");
  const method = req.method;

  if (path === "health") return send(res, 200, { ok: true });
  if (path.startsWith("jobs")) return send(res, 404, { error: "not found" });
  if (!authed(req)) return send(res, 401, { error: "unauthorized" });

  try {
    if (method === "GET" && path === "overview") {
      const overview = await readJson("state/overview.json").catch(() => ({}));
      const lastRun = await readJson("state/last_run.json").catch(() => null);
      return send(res, 200, { ...overview, last_run: lastRun });
    }

    if (method === "GET" && path === "profile") {
      const raw = await readRaw("config/profile.json");
      return send(res, 200, JSON.parse(raw));
    }
    if (method === "PUT" && path === "profile") {
      const profile = req.body;
      if (!profile || typeof profile !== "object" || !profile.personal || !profile.preferences)
        return send(res, 400, { error: "invalid profile" });
      await writeJson("config/profile.json", profile, "dashboard: profile update");
      return send(res, 200, { ok: true });
    }
    if (method === "POST" && path === "profile/updates") {
      const text = String(req.body?.text || "").trim().slice(0, 2000);
      if (!text) return send(res, 400, { error: "empty update" });
      const profile = JSON.parse(await readRaw("config/profile.json"));
      const updates = Array.isArray(profile.live_updates) ? profile.live_updates : [];
      updates.push({ at: new Date().toISOString(), text });
      profile.live_updates = updates.slice(-50);
      await writeJson("config/profile.json", profile, "dashboard: live update");
      return send(res, 200, { ok: true });
    }
    if (method === "GET" && path === "profile/updates") {
      const profile = JSON.parse(await readRaw("config/profile.json"));
      return send(res, 200, { updates: profile.live_updates || [] });
    }

    if (method === "GET" && path === "activity") {
      const lastRun = await readJson("state/last_run.json").catch(() => null);
      return send(res, 200, lastRun?.logs || { harvester: [], apply_runner: [], bot: [] });
    }

    if (method === "GET" && path === "controls") {
      const controls = await readJson("state/controls.json").catch(() => ({}));
      return send(res, 200, controls);
    }
    const pm = path.match(/^(pause|resume)$/);
    if (method === "POST" && pm) {
      const controls = await readJson("state/controls.json").catch(() => ({}));
      controls.paused = pm[1] === "pause";
      controls.at = new Date().toISOString();
      await writeJson("state/controls.json", controls, `dashboard: ${pm[1]}`);
      return send(res, 200, { ok: true, paused: controls.paused });
    }

    if (method === "POST" && path === "harvest") {
      await gh(`/repos/${env().codeRepo}/actions/workflows/job-agent.yml/dispatches`, {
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
