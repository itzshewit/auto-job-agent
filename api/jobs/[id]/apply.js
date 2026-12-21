import { send, authed, readJson, writeJson, gh, env } from "../../_lib.js";

export default async function handler(req, res) {
  if (req.method !== "POST") return send(res, 405, { error: "method not allowed" });
  if (!authed(req)) return send(res, 401, { error: "unauthorized" });
  try {
    const id = String(req.query.id);
    const overrides = await readJson("state/overrides.json").catch(() => ({}));
    overrides[id] = { status: "AUTO_QUEUED", at: new Date().toISOString() };
    await writeJson("state/overrides.json", overrides, `dashboard: apply job ${id}`);
    // kick a pipeline run so the apply happens on the next cycle
    try {
      await gh(`/repos/${env().codeRepo}/actions/workflows/job-agent.yml/dispatches`, {
        method: "POST",
        body: { ref: "main" },
      });
    } catch (e) {
      console.error("dispatch failed:", e);
    }
    return send(res, 200, { ok: true, status: "AUTO_QUEUED" });
  } catch (e) {
    return send(res, 500, { error: String(e).slice(0, 300) });
  }
}
