// The replay steps (src/replay_core.ts) on a real SQLite database behind the D1 API, with a step object that retries the way the
// Workflows engine does (no waiting). The real engine, with real delays, is covered by test/e2e_replay_workerd.mjs.
import test from "node:test";
import assert from "node:assert/strict";
import { runReplay, REPLAY_RETRY, SinkRejected } from "../src/replay_core.ts";
import { openDb, envFor, stubSink } from "./helpers.mjs";

class FakeNonRetryable extends Error {}

/** step.do with the engine's semantics: a thrown error is retried up to `limit` more times, NonRetryableError is not. */
function fakeStep() {
  const ran = [];
  return {
    ran,
    do: async (name, a, b) => {
      const [cfg, fn] = typeof a === "function" ? [{}, a] : [a, b];
      const tries = (cfg.retries?.limit ?? 0) + 1;
      let last;
      for (let i = 0; i < tries; i++) {
        ran.push(name);
        try { return await fn(); } catch (e) { last = e; if (e instanceof FakeNonRetryable) break; }
      }
      throw last;
    },
  };
}

const T0 = Date.parse("2026-10-22T08:00:00Z");
function world(state = "dead", id = "d1") {
  const db = openDb();
  const body = JSON.stringify({ webhookId: id, type: "ContactCreate", locationId: "loc_1", timestamp: new Date(T0).toISOString() });
  db.raw.prepare(`INSERT INTO inbox (webhook_id, type, location_id, body, received_at, state, attempts, next_at, last_error) VALUES (?, 'ContactCreate', 'loc_1', ?, ?, ?, 1, ?, 'sink answered 422')`).run(id, body, T0, state, T0);
  db.raw.prepare(`INSERT INTO deliveries (webhook_id, attempt, at, status, ok) VALUES (?, 1, ?, 422, 0)`).run(id, T0);
  const env = envFor(db, "unused", { SINK_TOKEN: "replay-sink-token" });
  const row = () => db.raw.prepare("SELECT state, attempts, last_error, claim_until FROM inbox WHERE webhook_id = ?").get(id);
  const log = () => db.raw.prepare("SELECT attempt, status, ok FROM deliveries WHERE webhook_id = ? ORDER BY attempt").all(id);
  return { db, env, row, log, body, id };
}

test("a dead row is replayed: the sink gets the original body, the same Idempotency-Key and the bearer token; the row ends done", async () => {
  const w = world();
  const sink = stubSink(() => new Response("ok", { status: 200 }));
  try {
    const out = await runReplay(w.env, w.id, fakeStep(), FakeNonRetryable);
    assert.deepEqual(out, { webhookId: "d1", state: "done" });
    assert.equal(sink.calls.length, 1);
    assert.equal(sink.calls[0].key, "d1");
    assert.equal(sink.calls[0].auth, "Bearer replay-sink-token");
    assert.equal(sink.calls[0].body, w.body);
  } finally { sink.restore(); }
  assert.deepEqual({ ...w.row() }, { state: "done", attempts: 2, last_error: null, claim_until: null });
  assert.deepEqual(w.log().map((r) => ({ ...r })), [{ attempt: 1, status: 422, ok: 0 }, { attempt: 2, status: 200, ok: 1 }]);
});

test("a sink that answers 500 twice and then 200: three forwards, each logged, the row ends done", async () => {
  const w = world();
  const sink = stubSink((_c, n) => new Response("", { status: n < 3 ? 500 : 200 }));
  try {
    const out = await runReplay(w.env, w.id, fakeStep(), FakeNonRetryable);
    assert.equal(out.state, "done");
    assert.equal(sink.calls.length, 3);
  } finally { sink.restore(); }
  assert.deepEqual(w.log().map((r) => [r.attempt, r.status, r.ok]), [[1, 422, 0], [2, 500, 0], [3, 500, 0], [4, 200, 1]]);
  assert.equal(w.row().state, "done");
  assert.equal(w.row().attempts, 4);
});

test("a sink that keeps failing leaves the row dead with the reason, after the retry limit and no more", async () => {
  const w = world();
  const sink = stubSink(() => new Response("", { status: 500 }));
  let out;
  try { out = await runReplay(w.env, w.id, fakeStep(), FakeNonRetryable); } finally { sink.restore(); }
  assert.equal(sink.calls.length, REPLAY_RETRY.limit + 1);
  assert.deepEqual(out, { webhookId: "d1", state: "dead", error: "sink answered 500" });
  assert.equal(w.row().state, "dead");
  assert.equal(w.row().last_error, "sink answered 500");
  assert.equal(w.log().filter((r) => r.ok === 1).length, 0);
});

test("a permanent 4xx is not retried and leaves the row dead; a 429 is retried", async () => {
  const w = world();
  const hard = stubSink(() => new Response("", { status: 422 }));
  try { await runReplay(w.env, w.id, fakeStep(), FakeNonRetryable); } finally { hard.restore(); }
  assert.equal(hard.calls.length, 1);
  assert.equal(w.row().state, "dead");
  const w2 = world();
  const soft = stubSink((_c, n) => new Response("", { status: n === 1 ? 429 : 200 }));
  try { assert.equal((await runReplay(w2.env, w2.id, fakeStep(), FakeNonRetryable)).state, "done"); } finally { soft.restore(); }
  assert.equal(soft.calls.length, 2);
});

test("a network error is retried like a 500 and logged with a null status", async () => {
  const w = world();
  const sink = stubSink((_c, n) => { if (n === 1) throw new Error("connection refused"); return new Response("", { status: 200 }); });
  try { assert.equal((await runReplay(w.env, w.id, fakeStep(), FakeNonRetryable)).state, "done"); } finally { sink.restore(); }
  assert.deepEqual(w.log().map((r) => [r.attempt, r.status, r.ok]), [[1, 422, 0], [2, null, 0], [3, 200, 1]]);
});

test("a row that is not dead, or does not exist, is refused before any forward", async () => {
  for (const state of ["pending", "claimed", "done"]) {
    const w = world(state);
    const sink = stubSink(() => new Response("", { status: 200 }));
    try { await assert.rejects(runReplay(w.env, w.id, fakeStep(), FakeNonRetryable), /only a dead row is replayed/); } finally { sink.restore(); }
    assert.equal(sink.calls.length, 0, state);
    assert.equal(w.row().state, state);
  }
  const w = world();
  const sink = stubSink(() => new Response("", { status: 200 }));
  try { await assert.rejects(runReplay(w.env, "ghost", fakeStep(), FakeNonRetryable), /no inbox row ghost/); } finally { sink.restore(); }
  assert.equal(sink.calls.length, 0);
});

test("the mark step does not touch a row that was finished some other way while the replay ran", async () => {
  const w = world();
  const sink = stubSink(() => { w.db.raw.prepare("UPDATE inbox SET state = 'done', last_error = 'by hand' WHERE webhook_id = 'd1'").run(); return new Response("", { status: 500 }); });
  try { await runReplay(w.env, w.id, fakeStep(), FakeNonRetryable); } finally { sink.restore(); }
  assert.equal(w.row().state, "done");
  assert.equal(w.row().last_error, "by hand");
});

test("a row put back to pending by hand while the replay ran is not marked done by it", async () => {
  const w = world();
  const sink = stubSink(() => { w.db.raw.prepare("UPDATE inbox SET state = 'pending' WHERE webhook_id = 'd1'").run(); return new Response("", { status: 200 }); });
  try { await runReplay(w.env, w.id, fakeStep(), FakeNonRetryable); } finally { sink.restore(); }
  assert.equal(w.row().state, "pending");
});

test("the retry policy handed to the Workflows engine is 3 retries, 1 second, exponential backoff", () => {
  assert.deepEqual({ ...REPLAY_RETRY }, { limit: 3, delay: "1 second", backoff: "exponential" });
});

test("SinkRejected marks only a 4xx about the payload as permanent", async () => {
  assert.equal(new SinkRejected("x", true).permanent, true);
  assert.equal(new SinkRejected("x", false).permanent, false);
});

function rng(seed) { let s = seed >>> 0; return () => ((s = (Math.imul(s, 1664525) + 1013904223) >>> 0) / 2 ** 32); }

for (const seed of [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12]) {
  test(`property: seed ${seed}, random sink answers keep the replay rules`, async () => {
    const rand = rng(seed);
    const w = world();
    const outcomes = [];
    const sink = stubSink(() => {
      const roll = rand();
      outcomes.push(roll);
      if (roll < 0.15) throw new Error("socket hang up");
      return new Response("", { status: roll < 0.5 ? 500 : roll < 0.6 ? 422 : roll < 0.7 ? 429 : 200 });
    });
    let out;
    try { out = await runReplay(w.env, w.id, fakeStep(), FakeNonRetryable); } finally { sink.restore(); }
    const log = w.log();
    assert.ok(sink.calls.length >= 1 && sink.calls.length <= REPLAY_RETRY.limit + 1, "never more than the retry limit allows");
    assert.equal(log.length, sink.calls.length + 1, "one log row per forward, after the original attempt");
    assert.deepEqual(log.map((r) => r.attempt), log.map((_, i) => i + 1), "attempt numbers run 1, 2, 3 with no gap and no repeat");
    assert.equal(log.filter((r) => r.ok === 1).length <= 1, true, "at most one successful forward");
    const last = log[log.length - 1];
    assert.equal(out.state, last.ok === 1 ? "done" : "dead", "done exactly when the last forward succeeded");
    assert.equal(w.row().state, out.state);
    assert.equal(w.row().attempts, log.length);
    assert.ok(["done", "dead"].includes(w.row().state), "never left pending or claimed");
    if (out.state === "done") assert.equal(w.row().last_error, null);
    else assert.ok(w.row().last_error);
  });
}
