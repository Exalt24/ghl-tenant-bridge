# Edge receiver

A Cloudflare Worker in front of the bridge. It takes GoHighLevel webhooks, checks the Ed25519 signature, stores each delivery once in D1 and forwards it to a sink on a schedule, so a slow or down backend never costs a delivery.

```
GHL --POST /webhooks/ghl--> verify X-GHL-Signature --> D1 inbox (primary key = webhookId) --> 200
                                                          |
                                   |-- send {webhookId} --> Queue --> queue(): claim that row --> POST SINK_URL --> ack | retry | dead letter
                              cron every 5 min (sweeper): claim due rows --> POST SINK_URL (Idempotency-Key) --> done | retry with backoff | dead
```

## Why it is built this way

- Duplicates are stopped by the database. The inbox primary key is HighLevel's own `webhookId`, so two deliveries that arrive at the same moment cannot both insert. KV was not used for this on purpose: it is eventually consistent, and Cloudflare's docs say a change can take 60 seconds or more to show up in other locations.
- A drain claims rows in one `UPDATE ... RETURNING`, so two overlapping cron runs cannot hold the same row, and a claim that expires after two minutes is picked up again. Cloudflare's cron pages do not say what happens when a run overlaps the previous one, so the handler is safe either way.
- The state change and the attempt log are one `batch`, which D1 runs as a single transaction.
- HighLevel retries a failed delivery up to 12 times with exponential backoff. It publishes neither how long those retries last nor a replay window, so a delivery is accepted when its timestamp is younger than the 30 days the dedupe rows are kept, and refused when older.

## Run it

```
cd edge
npm install
npm run test:all
```

`test:all` runs the typecheck, 101 offline tests (seeded property tests among them), 68 mutants that must all be caught and two end-to-end runs in real workerd through `wrangler dev --local`: 14 checks for the receiver and 24 for the admin API and the replay Workflow. Last full run 2026-12-10: typecheck clean, 101 of 101, 68 of 68, 14 of 14, 24 of 24. (The earlier run on 2026-10-30, before the three additions below, was 43 of 43, 28 of 28, 14 of 14; its output is in the repo at docs/test-runs/2026-10-30-edge-test-all.txt.)

To deploy: `wrangler d1 create ghl-edge`, paste the id into `wrangler.toml`, `wrangler d1 execute ghl-edge --remote --file schema.sql`, `wrangler queues create ghl-forward` and `wrangler queues create ghl-forward-dlq`, `wrangler secret put SINK_TOKEN`, `wrangler secret put ADMIN_TOKEN`, set `SINK_URL` in the `[vars]` of `wrangler.toml` (a value typed into the Cloudflare dashboard is overwritten by the next `wrangler deploy`, and the placeholder host makes every forward fail while the Worker still answers 200 to HighLevel), `wrangler deploy`. `/health` answers 200 whatever the counts, so point a monitor at `inbox.dead` and alert when it is above 0.

## Hono, Workflows and Drizzle

Three additions on top of the receiver. The webhook handler (`ingest` in `src/core.ts`) is unchanged; it is now mounted as one route of a Hono app.

**Hono.** `createApp` in `src/core.ts` routes `POST /webhooks/ghl` (any other method on that path is still 405), `GET /health` and an admin API in `src/admin.ts`: `GET /deliveries` (filter `?status=pending|claimed|done|dead`, `?limit=` up to 100, newest first, no payload bodies), `GET /deliveries/:id` (the row, its body and the attempt log) and the two replay routes below. The admin routes sit behind Hono's `bearerAuth` with the `ADMIN_TOKEN` secret, compared with Hono's `timingSafeEqual`. With no secret set the admin API answers 401 to everyone. Tested with 12 offline tests in `test/admin.test.mjs` (a wrong, short, long or missing token is refused on every admin route and a refused replay starts nothing) and again over HTTP in workerd.

**Cloudflare Workflows.** `ReplayWorkflow` (`src/replay.ts`, steps in `src/replay_core.ts`) replays one dead row: a step loads the row, a step forwards it to the sink with `retries: { limit: 3, delay: "1 second", backoff: "exponential" }`, and a step marks the row `done` or leaves it `dead` with the sink's error. A 4xx about the payload is thrown as `NonRetryableError`, so the engine does not retry it. Every forward attempt is added to the `deliveries` log with the next attempt number. `POST /deliveries/:id/replay` starts an instance for a dead row (202 and an instance id; 409 for a row in any other state, 404 for an unknown one) and `GET /replays/:instanceId` returns the instance status and output. The binding is in `wrangler.toml`. Tested in `test/e2e_replay_workerd.mjs` against `wrangler dev --local` (real workerd, the local Workflows engine, a local D1 database) with a stand-in sink on 127.0.0.1: a signed delivery is refused by the sink and ends dead, the replay forwards, the sink answers 500 and then 200 after the engine's backoff, and the status read back over HTTP is `complete` with the row `done`. A second row against a sink that always answers 500 ends `dead` after four forwards with no successful attempt logged. The steps also run in Node against real SQLite in `test/replay.test.mjs`, including a seeded property test over random sink answers.

**Drizzle ORM, on D1 and on PostgreSQL.** `src/schema.ts` describes `inbox` and `deliveries` with `drizzle-orm/sqlite-core`, and `drizzle-orm/d1` runs the admin reads and the replay's row load. The webhook, drain and queue SQL in `core.ts` is still hand-written. `schema.sql` remains the file a deploy applies, and `test/drizzle_schema.test.mjs` applies it to a SQLite database and fails when the Drizzle description differs (columns, types, defaults, keys, the index, the state check); 13 deliberate edits to a copy of `schema.sql` each have to be reported. On the PostgreSQL side `src/pg_schema.ts` describes a `deliveries_mirror` table with `drizzle-orm/pg-core`, `drizzle-kit generate` wrote the SQL migration in `drizzle/`, and `exportToPostgres(db, rows)` in `src/mirror.ts` upserts rows by webhook id (the same rows twice change nothing, a row whose state moved is updated, a repeated id inside one batch is merged, batches go out in chunks of 500). `test/pg_mirror.test.mjs` runs the migration and the export on a real PostgreSQL engine, PGlite (`@electric-sql/pglite`, Postgres compiled to WebAssembly and run inside the test process through `drizzle-orm/pglite`). It ran against in-process Postgres, not against a hosted PlanetScale or any other hosted database, and nothing in this repo has been run against one.

Each new guard has a mutant in `test/mutants.mjs` that deletes or weakens it and must turn a test red (a missing bearer check, an unset secret that opens the API, a prefix compare, a lost retry policy, a failed replay marked done, a Drizzle default or index that drifts from `schema.sql`, a dropped upsert column).

## Limits

- The queue ran only in `wrangler dev --local` (Miniflare). No Cloudflare queue exists, `ghl-forward` and `ghl-forward-dlq` are not created, nothing is subscribed to the dead letter queue, and Cloudflare documents consumer concurrency as unsupported locally, so retry timing and concurrency are unproven on the real service. Queue delivery is at least once: a message can arrive twice, and the consumer acks a row that is already done instead of forwarding it again. If a send to the queue fails, the webhook is still answered 200 and the cron drain delivers the row.
- The Workflow ran only in `wrangler dev --local`, and the admin reads ran on local D1 (SQLite) and on SQLite behind a D1-shaped wrapper in Node. No Cloudflare Workflows instance or hosted D1 database was used, so the engine's behaviour on the real service (limits, retry timing under load) is unproven. A replay forwards to the same sink as the first delivery and relies on the sink ignoring a repeated `Idempotency-Key`.
- Not deployed. The free plan allows 5 cron triggers per account and the account this was built on uses all 5, so the cron is proven in workerd with `--test-scheduled`, not on the edge network.
- The signature check was proven against signatures made with a test key. The published HighLevel key is what production uses, and no real HighLevel delivery has been sent to this Worker.
- A sink answer of 400, 410, 413 or 422 marks the row `dead` at once and nothing requeues it; 401, 403, 404, 408 and 429 are retried up to six attempts with backoff, so a rotated token or a moved route that is fixed within about an hour (six attempts over 62 minutes) loses nothing, and a longer outage ends in `dead` rows that `/health` counts. To resend them: `UPDATE inbox SET state='pending', next_at=0 WHERE state='dead'` (leave `attempts` alone: the delivery log is keyed on webhook id plus attempt, so resetting it to 0 makes the next forward collide and the drain throw; each requeued row gets one more try and goes dead again if that fails).
- One sink, one tenant. The forward is at-least-once: if the sink handles a request and then times out, it sees the same `Idempotency-Key` again and has to ignore the repeat.
- Free-plan CPU time is 10 ms per request. The signature check and one insert fit, and no load test was run.
