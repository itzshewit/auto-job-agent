import { send, authed, readJson, writeJson } from "../../_lib.js";

export default async function handler(req, res) {
  if (req.method !== "POST") return send(res, 405, { error: "method not allowed" });
  if (!authed(req)) return send(res, 401, { error: "unauthorized" });
  try {
    const id = String(req.query.id);
    const { status, note } = req.body || {};
    if (!status) return send(res, 400, { error: "status required" });
    const overrides = await readJson("state/overrides.json").catch(() => ({}));
    overrides[id] = { status, note: note || null, at: new Date().toISOString() };
    await writeJson(
      "state/overrides.json",
      overrides,
      `dashboard: job ${id} -> ${status}`
    );
    return send(res, 200, { ok: true });
  } catch (e) {
    return send(res, 500, { error: String(e).slice(0, 300) });
  }
}
