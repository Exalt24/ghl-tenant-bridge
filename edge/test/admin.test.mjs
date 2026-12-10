// The Hono routes: the bearer-protected admin API (Drizzle reads on a real SQLite database behind the D1 API) and the replay
// routes (a recording stand-in for the Workflows binding; the real engine is exercised in test/e2e_replay_workerd.mjs).
import test from "node:test";
import assert from "node:assert/strict";
import { createWorker } from "../src/core.ts";
import { openDb, envFor, fakeWorkflow, newKeyPair, signedRequest, event } from "./helpers.mjs";

const TOKEN = "admin-test-token-" + "0123456789abcdef";
const NOW = Date.parse("2026-10-22T08:00:00Z");
const authed = { authorization: `Bearer ${TOKEN}` };

function seed(db, id, { state = "pending", receivedAt = NOW, attempts = 0, lastError = null, body = null } = {}) {
  db.raw
    .prepare(`INSERT INTO inbox (webhook_id, type, location_id, body, received_at, state, attempts, next_at, last_error) VALUES (?, 'ContactCreate', 'loc_1', ?, ?, ?, ?, ?, ?)`)
    .run(id, body ?? JSON.stringify({ webhookId: id, secretish: "payload-text" }), receivedAt, state, attempts, receivedAt, lastError);
}

function world(extraEnv = {}) {
  const db = openDb();
  const worker = createWorker(() => NOW);
  const env = envFor(db, "unused", { ADMIN_TOKEN: TOKEN, ...extraEnv });
  const get = (path, headers = authed) => worker.fetch(new Request(`https://edge.test${path}`, { headers }), env);
  const post = (path, headers = authed) => worker.fetch(new Request(`https://edge.test${path}`, { method: "POST", headers }), env);
  return { db, worker, env, get, post };
}

const ADMIN_ROUTES = [
  ["GET", "/deliveries"],
  ["GET", "/deliveries/x"],
  ["POST", "/deliveries/x/replay"],
  ["GET", "/replays/some-instance"],
];

test("admin routes: a correct bearer token passes (positive control), every wrong or missing one is refused", async () => {
  const w = world({ REPLAY_WORKFLOW: fakeWorkflow({ "some-instance": { status: "running" } }) });
  seed(w.db, "x", { state: "dead" });
  for (const [method, path] of ADMIN_ROUTES) {
    const call = (headers) => w.worker.fetch(new Request(`https://edge.test${path}`, { method, headers }), w.env);
    const ok = await call(authed);
    assert.ok(ok.status < 300, `${method} ${path} with the right token answered ${ok.status}`);
    assert.equal((await call({})).status, 401, `${method} ${path} with no header`);
    assert.equal((await call({ authorization: "Bearer wrong-token" })).status, 401, `${method} ${path} wrong token`);
    assert.equal((await call({ authorization: `Bearer ${TOKEN}x` })).status, 401, `${method} ${path} token plus one character`);
    assert.equal((await call({ authorization: `Bearer ${TOKEN.slice(0, -1)}` })).status, 401, `${method} ${path} token minus one character`);
    assert.equal((await call({ authorization: `Bearer ${TOKEN.toUpperCase()}` })).status, 401, `${method} ${path} wrong case`);
    assert.equal((await call({ authorization: `Basic ${TOKEN}` })).status, 400, `${method} ${path} wrong scheme (Hono answers a malformed header 400)`);
  }
});

test("the token is compared with Hono's timingSafeEqual, never with === or a prefix test (timing cannot be asserted, the source can)", async () => {
  const src = (await import("node:fs")).readFileSync(new URL("../src/admin.ts", import.meta.url), "utf8").replace(/\/\*[\s\S]*?\*\//g, "").replace(/\/\/.*$/gm, "");
  assert.match(src, /import \{ timingSafeEqual \} from "hono\/utils\/buffer"/);
  assert.match(src, /return timingSafeEqual\(expected, token\)/);
  assert.ok(!/expected\s*===|===\s*expected|token\.startsWith|\.includes\(token/.test(src));
});

test("without ADMIN_TOKEN set the admin API is closed to everyone, including a request that guesses an empty or undefined token", async () => {
  const w = world();
  delete w.env.ADMIN_TOKEN;
  for (const token of ["undefined", "null", "x"]) {
    assert.equal((await w.get("/deliveries", { authorization: `Bearer ${token}` })).status, 401);
  }
  assert.equal((await w.get("/deliveries", {})).status, 401);
});

test("an unauthenticated replay request starts nothing", async () => {
  const wf = fakeWorkflow();
  const w = world({ REPLAY_WORKFLOW: wf });
  seed(w.db, "d1", { state: "dead" });
  assert.equal((await w.post("/deliveries/d1/replay", {})).status, 401);
  assert.equal((await w.post("/deliveries/d1/replay", { authorization: "Bearer nope" })).status, 401);
  assert.equal(wf.created.length, 0);
  assert.equal((await w.post("/deliveries/d1/replay")).status, 202); // positive control
  assert.equal(wf.created.length, 1);
});

test("the public routes keep working with no token: /health and the webhook (still refused by signature, not by bearer)", async () => {
  const w = world();
  const keys = await newKeyPair();
  assert.equal((await w.get("/health", {})).status, 200);
  const res = await w.worker.fetch(await signedRequest(keys.privateKey, event("pub-1", NOW)), envFor(w.db, keys.publicB64, { ADMIN_TOKEN: TOKEN }));
  assert.equal(res.status, 200);
  const bad = await w.worker.fetch(new Request("https://edge.test/webhooks/ghl", { method: "POST", body: "{}" }), w.env);
  assert.equal(bad.status, 401);
  assert.deepEqual(await bad.json(), { error: "bad-signature" });
});

test("GET /deliveries: newest first, filter by status, limit, and no payload body in the list", async () => {
  const w = world();
  seed(w.db, "a", { state: "done", receivedAt: NOW - 3000 });
  seed(w.db, "b", { state: "dead", receivedAt: NOW - 2000, attempts: 6, lastError: "sink answered 500" });
  seed(w.db, "c", { state: "pending", receivedAt: NOW - 1000 });
  seed(w.db, "d", { state: "dead", receivedAt: NOW });
  const all = await (await w.get("/deliveries")).json();
  assert.deepEqual(all.deliveries.map((r) => r.webhookId), ["d", "c", "b", "a"]);
  const dead = await (await w.get("/deliveries?status=dead")).json();
  assert.deepEqual(dead.deliveries.map((r) => r.webhookId), ["d", "b"]);
  assert.equal(dead.deliveries[1].lastError, "sink answered 500");
  assert.equal(dead.deliveries[1].attempts, 6);
  const two = await (await w.get("/deliveries?limit=2")).json();
  assert.deepEqual(two.deliveries.map((r) => r.webhookId), ["d", "c"]);
  const text = JSON.stringify(all);
  assert.ok(!text.includes("payload-text") && !("body" in all.deliveries[0]), "the list must not carry payload bodies");
});

test("GET /deliveries: a bad status or limit is 400, a limit above the cap is clamped, an empty filter result is an empty list", async () => {
  const w = world();
  for (let i = 0; i < 105; i++) seed(w.db, `r${String(i).padStart(3, "0")}`, { receivedAt: NOW - i });
  assert.equal((await w.get("/deliveries?status=bogus")).status, 400);
  for (const bad of ["0", "-1", "abc", "1.5", ""]) assert.equal((await w.get(`/deliveries?limit=${bad}`)).status, 400, `limit=${bad}`);
  assert.equal((await (await w.get("/deliveries?limit=1000")).json()).deliveries.length, 100);
  assert.equal((await (await w.get("/deliveries")).json()).deliveries.length, 50);
  assert.deepEqual(await (await w.get("/deliveries?status=dead")).json(), { deliveries: [] });
});

test("GET /deliveries/:id: the row with its body and the attempt log in attempt order; an unknown id is 404", async () => {
  const w = world();
  seed(w.db, "z", { state: "dead", attempts: 2 });
  w.db.raw.prepare(`INSERT INTO deliveries (webhook_id, attempt, at, status, ok) VALUES ('z', 2, 20, 503, 0), ('z', 1, 10, 503, 0), ('other', 1, 5, 200, 1)`).run();
  const res = await w.get("/deliveries/z");
  assert.equal(res.status, 200);
  const j = await res.json();
  assert.equal(j.delivery.webhookId, "z");
  assert.equal(j.delivery.state, "dead");
  assert.ok(j.delivery.body.includes("payload-text"));
  assert.deepEqual(j.attempts.map((a) => [a.attempt, a.status, a.ok]), [[1, 503, 0], [2, 503, 0]]);
  assert.equal((await w.get("/deliveries/nope")).status, 404);
});

test("POST /deliveries/:id/replay: a dead row starts one workflow instance with its id; pending, claimed and done rows are 409 and start nothing", async () => {
  const wf = fakeWorkflow();
  const w = world({ REPLAY_WORKFLOW: wf });
  seed(w.db, "dead1", { state: "dead" });
  for (const s of ["pending", "claimed", "done"]) seed(w.db, `row-${s}`, { state: s });
  const ok = await w.post("/deliveries/dead1/replay");
  assert.equal(ok.status, 202);
  const { instanceId } = await ok.json();
  assert.match(instanceId, /^replay-[0-9a-f-]{36}$/);
  assert.deepEqual(wf.created, [{ id: instanceId, params: { webhookId: "dead1" } }]);
  for (const s of ["pending", "claimed", "done"]) {
    const res = await w.post(`/deliveries/row-${s}/replay`);
    assert.equal(res.status, 409, s);
    assert.deepEqual(await res.json(), { error: "not-dead", state: s });
  }
  assert.equal((await w.post("/deliveries/missing/replay")).status, 404);
  assert.equal(wf.created.length, 1);
});

test("replay routes answer 501 when the Workflow binding is missing, and the rest of the API is unaffected", async () => {
  const w = world();
  seed(w.db, "dead1", { state: "dead" });
  assert.equal((await w.post("/deliveries/dead1/replay")).status, 501);
  assert.equal((await w.get("/replays/abc")).status, 501);
  assert.equal((await w.get("/deliveries/dead1")).status, 200);
});

test("GET /replays/:instanceId returns the instance status; an unknown instance is 404", async () => {
  const w = world({ REPLAY_WORKFLOW: fakeWorkflow({ i1: { status: "complete", output: { webhookId: "d", state: "done" } }, i2: { status: "errored", error: "boom" } }) });
  assert.deepEqual(await (await w.get("/replays/i1")).json(), { instanceId: "i1", status: "complete", output: { webhookId: "d", state: "done" } });
  assert.deepEqual(await (await w.get("/replays/i2")).json(), { instanceId: "i2", status: "errored", error: "boom" });
  assert.equal((await w.get("/replays/ghost")).status, 404);
});

test("unknown paths and wrong methods keep the old answers: JSON 404, and 405 on GET /webhooks/ghl", async () => {
  const w = world();
  const nf = await w.get("/nope", {});
  assert.equal(nf.status, 404);
  assert.deepEqual(await nf.json(), { error: "not-found" });
  assert.equal((await w.post("/health", {})).status, 404);
  assert.equal((await w.get("/webhooks/ghl", {})).status, 405);
});
