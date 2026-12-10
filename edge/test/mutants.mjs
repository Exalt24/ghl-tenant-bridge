// Mutation check: each mutant deletes or weakens ONE guard in a copy of core.ts, and the offline suite must go red.
// A guard whose removal leaves the suite green is a guard nobody tests. Run: node test/mutants.mjs
import { cpSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { spawnSync } from "node:child_process";

const here = new URL("../", import.meta.url).pathname.replace(/^\/([A-Za-z]:)/, "$1");
const SRC = readFileSync(join(here, "src", "core.ts"), "utf8");
const TMP_ROOT = join(here, ".mutants-tmp");
mkdirSync(TMP_ROOT, { recursive: true });

const MUTANTS = [
  ["signature check removed", `if (!(await verifySignature(env, raw, req.headers.get("x-ghl-signature")))) {`, `if (false) {`],
  ["legacy header accepted", `req.headers.get("x-ghl-signature")))) {`, `req.headers.get("x-ghl-signature") ?? req.headers.get("x-wh-signature")))) {`],
  ["test key honoured outside test", `env.ENVIRONMENT === "test" && env.TEST_PUBLIC_KEY_B64`, `env.TEST_PUBLIC_KEY_B64`],
  ["duplicate insert not ignored", ` ON CONFLICT(webhook_id) DO NOTHING`, ``],
  ["duplicate reported as new", `duplicate: res.meta.changes === 0`, `duplicate: false`],
  ["age window removed", `if (now - sent > MAX_AGE_MS || sent - now > MAX_FUTURE_MS) return json(400, { error: "stale-or-future" });`, ``],
  ["age window wider than retention", `export const MAX_AGE_MS = RETENTION_MS;`, `export const MAX_AGE_MS = RETENTION_MS * 2;`],
  ["body cap removed", `if (total > max) {`, `if (false) {`],
  ["content-length cap removed", `if (declared > max) return null;`, ``],
  ["claim ignores expired claims", ` OR (state = 'claimed' AND claim_until < ?)`, ``],
  ["claim ignores the batch limit", `ORDER BY next_at LIMIT ?)`, `ORDER BY next_at LIMIT 1000)`],
  ["claim does not mark the row claimed", `SET state = 'claimed', claim_until = ?, attempts = attempts + 1`, `SET claim_until = ?, attempts = attempts + 1`],
  ["outcome not batched", `await env.DB.batch([`, `for (const s of [`],
  ["idempotency key dropped", `"idempotency-key": row.webhook_id,`, ``],
  ["permanent 4xx retried", `const permanent = status !== null && status >= 400 && status < 500 && !RETRYABLE_4XX.has(status);`, `const permanent = false;`],
  ["auth failure treated as permanent", `const RETRYABLE_4XX = new Set([401, 403, 404, 408, 429]);`, `const RETRYABLE_4XX = new Set([408, 429]);`],
  ["attempt cap removed", `(permanent || row.attempts >= MAX_ATTEMPTS)`, `permanent`],
  ["backoff removed", `const backoffMs = (attempts: number): number => Math.min(60_000 * 2 ** attempts, 60 * 60_000);`, `const backoffMs = (_attempts: number): number => 0;`],
  ["retention prune removed", `await env.DB.prepare(\`DELETE FROM inbox WHERE state = 'done' AND received_at < ?\`).bind(now - RETENTION_MS).run();`, ``],
  // The queue: each guard below is one way at-least-once delivery turns into a double forward, a lost row or a poisoned batch.
  ["duplicate re-enqueued", `if (fresh && env.INBOX_QUEUE) {`, `if (env.INBOX_QUEUE) {`],
  ["a down queue fails the webhook", `} catch { /* the row is durable; the cron drain sweeps it */ }`, `} catch (e) { throw e; }`],
  ["body with no id retried", `if (typeof id !== "string" || id.length === 0) { msg.ack(); continue; }`, `if (false) { msg.ack(); continue; }`],
  ["consumer claims any due row", `(? IS NULL OR webhook_id = ?)`, `(? IS NULL OR webhook_id = webhook_id OR ? IS NULL)`],
  ["good forward not acked", `if (r.ok || r.dead) msg.ack();`, `if (r.dead) msg.ack();`],
  ["retry without backoff", `msg.retry({ delaySeconds: Math.ceil(backoffMs(row.attempts) / 1000) });`, `msg.retry();`],
  ["finished row not acked on redelivery", `if (!cur || cur.state === "done" || cur.state === "dead") msg.ack();`, `if (!cur) msg.ack();`],
  ["not-due row retried with no wait", `msg.retry({ delaySeconds: Math.min(3600, Math.max(30, Math.ceil((cur.next_at - now) / 1000))) });`, `msg.retry({ delaySeconds: 1 });`],
  ["one failing message throws the batch", `    } catch {\n      msg.retry({ delaySeconds: 60 });`, `    } catch (e) {\n      throw e;`],
];

// Mutants for the Hono routes, the admin API, Drizzle, the replay steps and the Postgres export. Each entry names the file it
// breaks and the test files that must go red (the Postgres file is slow, so each mutant runs only the tests that cover its file).
const WORKER_TESTS = ["test/worker.test.mjs", "test/admin.test.mjs"];
const MORE = [
  ["core.ts", WORKER_TESTS, [
    ["webhook route answers a GET like a POST", `c.req.method === "POST" ? ingest(c.req.raw, c.env, clock()) : json(405, { error: "method-not-allowed" })`, `ingest(c.req.raw, c.env, clock())`],
    ["unknown path is not JSON", `app.notFound(() => json(404, { error: "not-found" }));`, ``],
    ["admin routes not mounted", `mountAdmin(app);`, ``],
  ]],
  ["admin.ts", ["test/admin.test.mjs"], [
    ["list, detail and replay routes have no bearer check", `app.use("/deliveries/*", adminAuth);`, ``],
    ["replay status route has no bearer check", `app.use("/replays/*", adminAuth);`, ``],
    ["unset ADMIN_TOKEN opens the API", `if (!expected) return false;`, `if (!expected) return true;`],
    ["token compared by prefix", `return timingSafeEqual(expected, token);`, `return token.startsWith(expected);`],
    ["token compared with ===", `return timingSafeEqual(expected, token);`, `return expected === token;`],
    ["status filter ignored", `.where(status === undefined ? undefined : eq(inbox.state, status as InboxState))`, `.where(undefined)`],
    ["status not validated", `if (status !== undefined && !isState(status)) return c.json({ error: "bad-status" }, 400);`, ``],
    ["limit not validated", `if (!/^[0-9]+$/.test(limitRaw) || Number(limitRaw) < 1) return c.json({ error: "bad-limit" }, 400);`, ``],
    ["limit cap removed", `limit = Math.min(Number(limitRaw), MAX_LIMIT);`, `limit = Number(limitRaw);`],
    ["list sorted oldest first", `.orderBy(desc(inbox.receivedAt), asc(inbox.webhookId))`, `.orderBy(asc(inbox.receivedAt))`],
    ["list leaks the payload body", `nextAt: inbox.nextAt,`, `nextAt: inbox.nextAt, body: inbox.body,`],
    ["replay of a row that is not dead allowed", `if (row.state !== "dead") return c.json({ error: "not-dead", state: row.state }, 409);`, ``],
    ["replay starts the wrong row", `params: { webhookId: id }`, `params: { webhookId: "other" }`],
    ["replay without the binding crashes", `if (!c.env.REPLAY_WORKFLOW) return c.json({ error: "replay-not-configured" }, 501);\n    const id = c.req.param("id");`, `const id = c.req.param("id");`],
    ["unknown replay instance is a 500", `} catch {\n      return c.json({ error: "not-found" }, 404);`, `} catch (e) {\n      throw e;`],
  ]],
  ["schema.ts", ["test/drizzle_schema.test.mjs", "test/admin.test.mjs"], [
    ["Drizzle default drifts from schema.sql", `.notNull().default("pending")`, `.notNull().default("done")`],
    ["Drizzle index columns drift from schema.sql", `index("inbox_due").on(t.state, t.nextAt)`, `index("inbox_due").on(t.nextAt, t.state)`],
    ["Drizzle column name drifts from schema.sql", `lastError: text("last_error"),`, `lastError: text("last_err"),`],
    ["Drizzle state values drift from schema.sql", `["pending", "claimed", "done", "dead"] as const`, `["pending", "claimed", "done", "dead", "paused"] as const`],
  ]],
  ["replay_core.ts", ["test/replay.test.mjs"], [
    ["permanent 4xx retried by the Workflow", `if (e instanceof SinkRejected && e.permanent) throw new NonRetryable(e.message);`, ``],
    ["a row that is not dead is replayed", "if (r.state !== \"dead\") throw new NonRetryable(`row is ${r.state}, only a dead row is replayed`);", ``],
    ["replay drops the Idempotency-Key", `"idempotency-key": row.webhookId,`, ``],
    ["replay drops the bearer token", "...(env.SINK_TOKEN ? { authorization: `Bearer ${env.SINK_TOKEN}` } : {}),", ``],
    ["forward step has no retries", `{ retries: REPLAY_RETRY, timeout: REPLAY_STEP_TIMEOUT }`, `{ timeout: REPLAY_STEP_TIMEOUT }`],
    ["a failed replay marks the row done", `async () => markResult(env, webhookId, outcome));`, `async () => markResult(env, webhookId, { ok: true }));`],
    ["attempt number not advanced", `COALESCE(MAX(attempt), 0) + 1, ?, ?, ?`, `1, ?, ?, ?`],
    ["done update touches a row that is not dead", `attempts = \${attemptsSoFar} WHERE webhook_id = ? AND state = 'dead'\`\n    )\n      .bind(webhookId, webhookId)`, `attempts = \${attemptsSoFar} WHERE webhook_id = ?\`\n    )\n      .bind(webhookId, webhookId)`],
    ["failure update touches a row that is not dead", `attempts = \${attemptsSoFar} WHERE webhook_id = ? AND state = 'dead'\`)\n    .bind(outcome.error`, `attempts = \${attemptsSoFar} WHERE webhook_id = ?\`)\n    .bind(outcome.error`],
    ["retry delay removed", `delay: "1 second", backoff: "exponential"`, `delay: 0, backoff: "constant"`],
  ]],
  ["mirror.ts", ["test/pg_mirror.test.mjs"], [
    ["duplicate ids in one batch not merged", `for (const r of rows) byId.set(r.webhookId, r);`, `for (const r of rows) byId.set(r.webhookId + Math.random(), r);`],
    ["state change not written on conflict", `state: sql\`excluded.state\`,`, ``],
    ["cleared error not written on conflict", `lastError: sql\`excluded.last_error\`,`, ``],
    ["payload overwritten on conflict", `exportedAt: sql\`now()\`,`, `payload: sql\`excluded.payload\`, exportedAt: sql\`now()\`,`],
    ["rows past the first chunk dropped", `const unique = [...byId.values()];`, `const unique = [...byId.values()].slice(0, 500);`],
    ["count reports the input, not the upserted rows", `return unique.length;`, `return rows.length;`],
  ]],
  ["pg_schema.ts", ["test/pg_mirror.test.mjs"], [
    ["Postgres schema drifts from the migration: nullable type", `type: text("type").notNull(),`, `type: text("type"),`],
    ["Postgres schema drifts from the migration: column renamed", `lastError: text("last_error"),`, `lastError: text("last_err"),`],
  ]],
];

const ALL = [
  ...MUTANTS.map(([name, from, to]) => ({ file: "core.ts", tests: ["test/worker.test.mjs"], name, from, to })),
  ...MORE.flatMap(([file, tests, list]) => list.map(([name, from, to]) => ({ file, tests, name, from, to }))),
];

let failed = 0;
for (const { file, tests, name, from, to } of ALL) {
  const FILE_SRC = file === "core.ts" ? SRC : readFileSync(join(here, "src", file), "utf8");
  const count = FILE_SRC.split(from).length - 1;
  if (count !== 1) { console.log(`BROKEN MUTANT  ${name}: pattern found ${count} times in ${file}`); failed++; continue; }
  let mutated = FILE_SRC.replace(from, () => to);
  // The two structural mutants need a syntactically complete replacement.
  if (name === "outcome not batched") {
    mutated = mutated.replace(`    ),\n    env.DB.prepare(\`INSERT INTO deliveries (webhook_id, attempt, at, status, ok) VALUES (?, ?, ?, ?, ?)\`).bind(\n      row.webhook_id, row.attempts, now, status, ok ? 1 : 0\n    ),\n  ]);`, `    ),\n    env.DB.prepare(\`INSERT INTO deliveries (webhook_id, attempt, at, status, ok) VALUES (?, ?, ?, ?, ?)\`).bind(\n      row.webhook_id, row.attempts, now, status, ok ? 1 : 0\n    ),\n  ]) await s.run();`);
  }
  // The copy lives inside the edge folder, so `hono`, `drizzle-orm` and `@electric-sql/pglite` resolve from edge/node_modules.
  const dir = mkdtempSync(join(TMP_ROOT, "m-"));
  try {
    cpSync(join(here, "src"), join(dir, "src"), { recursive: true });
    cpSync(join(here, "test"), join(dir, "test"), { recursive: true });
    cpSync(join(here, "drizzle"), join(dir, "drizzle"), { recursive: true });
    for (const f of ["schema.sql", "wrangler.toml", "README.md", "package.json"]) cpSync(join(here, f), join(dir, f));
    writeFileSync(join(dir, "src", file), mutated);
    const r = spawnSync(process.execPath, ["--test", ...tests], { cwd: dir, encoding: "utf8", timeout: 240000 });
    const caught = r.status !== 0;
    console.log(`${caught ? "caught " : "SURVIVED"}  ${name}`);
    if (!caught) failed++;
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
}
rmSync(TMP_ROOT, { recursive: true, force: true });
console.log(failed === 0 ? `\nALL ${ALL.length} MUTANTS CAUGHT` : `\n${failed} PROBLEM(S)`);
process.exitCode = failed === 0 ? 0 : 1;
