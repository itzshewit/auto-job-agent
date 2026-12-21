import { send, authed, getJobs } from "../_lib.js";

export default async function handler(req, res) {
  if (req.method !== "GET") return send(res, 405, { error: "method not allowed" });
  if (!authed(req)) return send(res, 401, { error: "unauthorized" });
  try {
    const id = Number(req.query.id);
    const job = (await getJobs()).find((j) => j.id === id);
    if (!job) return send(res, 404, { error: "job not found" });
    return send(res, 200, job);
  } catch (e) {
    return send(res, 500, { error: String(e).slice(0, 300) });
  }
}
