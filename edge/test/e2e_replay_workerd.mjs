// The admin API and the ReplayWorkflow in the REAL Workers runtime (workerd, through `wrangler dev --local`), with a real local D1
// database, the real Workflows engine (local) and a stand-in sink on 127.0.0.1. A signed delivery goes in; the sink refuses it, so it
// ends dead; the admin API replays it through the Workflow; the sink fails once with a 500 and then accepts; the final status is read
// back over HTTP. Nothing here talks to Cloudflare. Run: node test/e2e_replay_workerd.mjs
import { createServer } from "node:http";
import { spawn } from "node:child_process";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { setTimeout as sleep } from "node:timers/promises";
import { newKeyPair, sign, event } from "./helpers.mjs";

const edgeDir = new URL("../", import.meta.url).pathname.replace(/^\/([A-Za-z]:)/, "$1");
const PORT = 8787 + Math.floor(Math.random() * 200);
const ADMIN = "e2e-admin-" + "token-0123456789";
const results = [];
const check = (name, ok, detail = "") => { results.push(ok); console.log(`${ok ? "PASS" : "FAIL"}  ${name}${ok || !detail ? "" : `  (${detail})`}`); };

// The sink answers each webhook id from a script of statuses, one per call; the last status repeats.
const script = { "wf-1": [422, 500, 200], "wf-2": [422, 500], "wf-3": [422, 200] };
const calls = {};
const sink = createServer((req, res) => {
  let body = "";
  req.on("data", (c) => (body += c));
  req.on("end", () => {
    const key = req.headers["idempotency-key"];
    (calls[key] ??= []).push({ auth: req.headers.authorization, body });
    const s = script[key] ?? [200];
    res.writeHead(s[Math.min(calls[key].length, s.length) - 1]).end("x");
  });
});
await new Promise((r) => sink.listen(0, "127.0.0.1", r));
const sinkUrl = `http://127.0.0.1:${sink.address().port}/in`;

const keys = await newKeyPair();
const state = mkdtempSync(join(tmpdir(), "edge-replay-e2e-"));
const wrangler = join(edgeDir, "node_modules", "wrangler", "bin", "wrangler.js");
const wr = spawn(process.execPath, [wrangler, "dev", "--local", "--port", String(PORT), "--persist-to", state,
  "--var", "ENVIRONMENT:test", "--var", `TEST_PUBLIC_KEY_B64:${keys.publicB64}`, "--var", `SINK_URL:${sinkUrl}`, "--var", "SINK_TOKEN:e2e-sink-token", "--var", `ADMIN_TOKEN:${ADMIN}`], { cwd: edgeDir, stdio: ["ignore", "pipe", "pipe"] });
let log = "";
wr.stdout.on("data", (d) => (log += d));
wr.stderr.on("data", (d) => (log += d));
const base = `http://127.0.0.1:${PORT}`;
const admin = { authorization: `Bearer ${ADMIN}` };
const api = (path, init = {}) => fetch(`${base}${path}`, { ...init, headers: { ...admin, ...(init.headers ?? {}) } });

async function until(what, fn, ms = 60000) {
  const end = Date.now() + ms;
  for (;;) {
    const v = await fn();
    if (v) return v;
    if (Date.now() > end) return null;
    await sleep(250);
  }
}

async function up() {
  for (let i = 0; i < 150; i++) {
    try { await fetch(`${base}/health`); return true; } catch { /* not listening yet */ }
    await sleep(300);
  }
  return false;
}

async function deliver(id) {
  const body = event(id, Date.now());
  return fetch(`${base}/webhooks/ghl`, { method: "POST", headers: { "x-ghl-signature": await sign(keys.privateKey, body) }, body });
}

async function replay(id) {
  const res = await api(`/deliveries/${id}/replay`, { method: "POST" });
  if (res.status !== 202) return { res };
  const { instanceId } = await res.json();
  let last;
  const done = await until("replay finished", async () => {
    last = await (await api(`/replays/${instanceId}`)).json();
    return ["complete", "errored", "terminated"].includes(last.status) ? last : null;
  });
  return { res, instanceId, final: done ?? last };
}

try {
  if (!(await up())) { console.log("FAIL  workerd never answered /health\n" + log.slice(-1500)); process.exit(1); }
  const exec = spawn(process.execPath, [wrangler, "d1", "execute", "ghl-edge", "--local", "--persist-to", state, "--file", join(edgeDir, "schema.sql")], { cwd: edgeDir, stdio: "ignore" });
  await new Promise((r) => exec.on("exit", r));

  // Three deliveries; the sink answers 422 the first time for each, so each ends dead without any cron tick (the queue consumer forwards).
  for (const id of ["wf-1", "wf-2", "wf-3"]) check(`signed delivery ${id} accepted`, (await deliver(id)).status === 200);
  const dead = await until("three dead rows", async () => {
    const j = await (await api("/deliveries?status=dead")).json();
    return j.deliveries.length === 3 ? j : null;
  }, 30000);
  check("the sink refused each first forward, so all three rows are dead (listed through Hono and Drizzle on D1)", dead !== null);
  check("the list carries no payload and names the sink error", dead !== null && dead.deliveries.every((d) => !("body" in d) && d.lastError === "sink answered 422"), JSON.stringify(dead));

  // Admin auth, in the real runtime.
  check("the admin API with no token is 401", (await fetch(`${base}/deliveries`)).status === 401);
  check("the admin API with a wrong token is 401", (await fetch(`${base}/deliveries`, { headers: { authorization: "Bearer wrong" } })).status === 401);
  check("replay with no token is 401 and starts nothing", (await fetch(`${base}/deliveries/wf-1/replay`, { method: "POST" })).status === 401 && (calls["wf-1"] ?? []).length === 1);
  check("GET /health still needs no token", (await fetch(`${base}/health`)).status === 200);

  // wf-1: the replay forwards, the sink answers 500, the Workflow retries with backoff, the sink answers 200.
  const r1 = await replay("wf-1");
  check("replay of a dead row is accepted (202) with an instance id", r1.res.status === 202 && /^replay-/.test(r1.instanceId ?? ""), String(r1.res.status));
  check("the Workflow instance completed", r1.final?.status === "complete", JSON.stringify(r1.final));
  check("its output says the row is done", r1.final?.output?.state === "done", JSON.stringify(r1.final));
  check("the sink saw the original refusal, one 500 and then the accepted retry: three calls, same Idempotency-Key", (calls["wf-1"] ?? []).length === 3, String((calls["wf-1"] ?? []).length));
  check("the replay forwards carried the bearer token and the original body", (calls["wf-1"] ?? []).slice(1).every((c) => c.auth === "Bearer e2e-sink-token" && c.body.includes("wf-1")));
  const d1 = await (await api("/deliveries/wf-1")).json();
  check("the row reads back as done with the attempt log 422, 500, 200", d1.delivery?.state === "done" && d1.attempts.map((a) => a.status).join() === "422,500,200" && d1.attempts.map((a) => a.ok).join() === "0,0,1", JSON.stringify(d1.attempts));

  // wf-3: succeeds on the first replay forward, no retry.
  const r3 = await replay("wf-3");
  check("a replay whose first forward is accepted completes with one sink call", r3.final?.output?.state === "done" && (calls["wf-3"] ?? []).length === 2, JSON.stringify(r3.final));

  // A done row is not replayed again.
  check("replaying a done row is 409", (await api("/deliveries/wf-1/replay", { method: "POST" })).status === 409);
  check("replaying an unknown id is 404", (await api("/deliveries/nope/replay", { method: "POST" })).status === 404);
  check("an unknown replay instance is 404", (await api("/replays/replay-does-not-exist")).status === 404);

  // wf-2: the sink keeps answering 500. The Workflow uses its retries (limit 3, so 4 forwards in total), then leaves the row dead.
  const r2 = await replay("wf-2");
  check("a replay against a sink that keeps failing still ends (the instance completes)", r2.final?.status === "complete", JSON.stringify(r2.final));
  check("it reports the row as dead with the sink error", r2.final?.output?.state === "dead" && r2.final?.output?.error === "sink answered 500", JSON.stringify(r2.final));
  check("the sink was called once for the original and four times for the replay, no more", (calls["wf-2"] ?? []).length === 5, String((calls["wf-2"] ?? []).length));
  const d2 = await (await api("/deliveries/wf-2")).json();
  check("the failing-sink row is NOT delivered: still dead, error kept, no successful attempt in the log", d2.delivery?.state === "dead" && d2.delivery.lastError === "sink answered 500" && d2.attempts.every((a) => a.ok === 0) && d2.attempts.length === 5, JSON.stringify(d2));

  const health = await (await fetch(`${base}/health`)).json();
  check("health counts two done and one dead", health.inbox?.done === 2 && health.inbox?.dead === 1, JSON.stringify(health));
} finally {
  wr.kill();
  sink.close();
  await sleep(500);
  try { rmSync(state, { recursive: true, force: true }); } catch { /* workerd may still hold a file; the OS temp cleaner takes it */ }
}
const failed = results.filter((r) => !r).length;
console.log(failed === 0 ? `\nALL ${results.length} WORKFLOW CHECKS PASSED` : `\n${failed} FAILED\n${log.slice(-2000)}`);
process.exit(failed === 0 ? 0 : 1);
