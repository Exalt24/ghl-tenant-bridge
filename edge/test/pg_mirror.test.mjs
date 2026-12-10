// exportToPostgres against a REAL PostgreSQL engine: PGlite runs Postgres itself (compiled to WASM) inside this process, so
// the generated migration and the upsert SQL execute on Postgres, not on a mock. No Docker, no network, no hosted database.
import test from "node:test";
import assert from "node:assert/strict";
import { PGlite } from "@electric-sql/pglite";
import { drizzle as drizzlePg } from "drizzle-orm/pglite";
import { migrate } from "drizzle-orm/pglite/migrator";
import { drizzle as drizzleD1 } from "drizzle-orm/d1";
import { getTableConfig } from "drizzle-orm/pg-core";
import { sql } from "drizzle-orm";
import { deliveriesMirror } from "../src/pg_schema.ts";
import { exportToPostgres, EXPORT_CHUNK } from "../src/mirror.ts";
import { inbox } from "../src/schema.ts";
import { openDb } from "./helpers.mjs";

const MIGRATIONS = new URL("../drizzle", import.meta.url).pathname.replace(/^\/([A-Za-z]:)/, "$1");
const T0 = Date.parse("2026-10-22T08:00:00Z");

async function pg({ migrated = true } = {}) {
  const client = new PGlite();
  const db = drizzlePg(client);
  if (migrated) await migrate(db, { migrationsFolder: MIGRATIONS });
  return { client, db };
}

function row(id, extra = {}) {
  return {
    webhookId: id, type: "ContactCreate", locationId: "loc_1", body: JSON.stringify({ webhookId: id, n: 1, nested: { a: [1, 2] } }),
    receivedAt: T0, state: "pending", attempts: 0, nextAt: T0, claimUntil: null, lastError: null, ...extra,
  };
}

const all = async (db) => (await db.execute(sql`SELECT * FROM deliveries_mirror ORDER BY webhook_id`)).rows;

test("this is PostgreSQL: the engine reports its own version", async () => {
  const { client } = await pg({ migrated: false });
  const { rows } = await client.query("SELECT version() AS v");
  assert.match(rows[0].v, /^PostgreSQL \d+/);
  await client.close();
});

test("the generated SQL migration runs on Postgres and builds the table the Drizzle schema describes", async () => {
  const { client, db } = await pg();
  const cols = (await db.execute(sql`SELECT column_name, data_type, is_nullable, column_default FROM information_schema.columns WHERE table_name = 'deliveries_mirror' ORDER BY column_name`)).rows;
  const cfg = getTableConfig(deliveriesMirror);
  assert.deepEqual(cols.map((c) => c.column_name), cfg.columns.map((c) => c.name).sort());
  for (const col of cfg.columns) {
    const c = cols.find((x) => x.column_name === col.name);
    assert.equal(c.is_nullable === "NO", col.notNull || col.primary, `${col.name} not null`);
  }
  const types = Object.fromEntries(cols.map((c) => [c.column_name, c.data_type]));
  assert.equal(types.payload, "jsonb");
  assert.equal(types.received_at, "timestamp with time zone");
  assert.equal(types.attempts, "integer");
  const idx = (await db.execute(sql`SELECT indexname FROM pg_indexes WHERE tablename = 'deliveries_mirror' ORDER BY indexname`)).rows.map((r) => r.indexname);
  assert.deepEqual(idx, ["deliveries_mirror_pkey", "deliveries_mirror_state_received"]);
  await client.close();
});

test("rows from the D1 side land in Postgres with their values, the payload as jsonb and the times as real timestamps", async () => {
  const { client, db } = await pg();
  const n = await exportToPostgres(db, [row("a", { state: "done", attempts: 2, lastError: "x", receivedAt: T0, nextAt: T0 + 60_000 }), row("b", { locationId: null })]);
  assert.equal(n, 2);
  const rows = await all(db);
  assert.equal(rows.length, 2);
  assert.equal(rows[0].webhook_id, "a");
  assert.equal(rows[0].state, "done");
  assert.equal(rows[0].attempts, 2);
  assert.equal(rows[0].last_error, "x");
  assert.deepEqual(rows[0].payload, { webhookId: "a", n: 1, nested: { a: [1, 2] } });
  assert.equal(new Date(rows[0].received_at).getTime(), T0);
  assert.equal(new Date(rows[0].next_at).getTime(), T0 + 60_000);
  assert.equal(rows[1].location_id, null);
  const jsonField = (await db.execute(sql`SELECT payload->'nested'->'a'->>1 AS two FROM deliveries_mirror WHERE webhook_id = 'a'`)).rows[0].two;
  assert.equal(jsonField, "2", "the payload is queryable as jsonb");
  await client.close();
});

test("export is idempotent: the same rows twice leave one row each and the same data", async () => {
  const { client, db } = await pg();
  const rows = [row("a"), row("b", { state: "dead", attempts: 6, lastError: "sink answered 500" })];
  await exportToPostgres(db, rows);
  const first = (await all(db)).map(({ exported_at, ...rest }) => rest);
  await exportToPostgres(db, rows);
  await exportToPostgres(db, rows);
  const again = await all(db);
  assert.equal(again.length, 2);
  assert.deepEqual(again.map(({ exported_at, ...rest }) => rest), first);
  await client.close();
});

test("a row whose state moved is updated in place, not duplicated; its payload and received time are left alone", async () => {
  const { client, db } = await pg();
  await exportToPostgres(db, [row("a")]);
  await exportToPostgres(db, [row("a", { state: "dead", attempts: 6, lastError: "sink answered 500", nextAt: T0 + 3_600_000, body: JSON.stringify({ changed: true }), receivedAt: T0 + 5 })]);
  const rows = await all(db);
  assert.equal(rows.length, 1);
  assert.equal(rows[0].state, "dead");
  assert.equal(rows[0].attempts, 6);
  assert.equal(rows[0].last_error, "sink answered 500");
  assert.equal(new Date(rows[0].next_at).getTime(), T0 + 3_600_000);
  assert.deepEqual(rows[0].payload, { webhookId: "a", n: 1, nested: { a: [1, 2] } });
  assert.equal(new Date(rows[0].received_at).getTime(), T0);
  await exportToPostgres(db, [row("a", { state: "done", attempts: 7, lastError: null })]);
  assert.equal((await all(db))[0].last_error, null, "a cleared error is cleared in the mirror too");
  await client.close();
});

test("the same webhook id twice in one batch does not break the statement; the last copy wins", async () => {
  const { client, db } = await pg();
  const n = await exportToPostgres(db, [row("a", { attempts: 1 }), row("a", { attempts: 3, state: "dead" }), row("b")]);
  assert.equal(n, 2);
  const rows = await all(db);
  assert.equal(rows.length, 2);
  assert.equal(rows[0].attempts, 3);
  assert.equal(rows[0].state, "dead");
  await client.close();
});

test("an empty export is a no-op, and a batch larger than one chunk arrives whole", async () => {
  const { client, db } = await pg();
  assert.equal(await exportToPostgres(db, []), 0);
  assert.equal((await all(db)).length, 0);
  const many = Array.from({ length: EXPORT_CHUNK * 2 + 37 }, (_, i) => row(`m${String(i).padStart(5, "0")}`, { attempts: i % 7 }));
  assert.equal(await exportToPostgres(db, many), many.length);
  assert.equal((await db.execute(sql`SELECT COUNT(*)::int AS n FROM deliveries_mirror`)).rows[0].n, many.length);
  await exportToPostgres(db, many);
  assert.equal((await db.execute(sql`SELECT COUNT(*)::int AS n FROM deliveries_mirror`)).rows[0].n, many.length);
  await client.close();
});

test("Postgres refuses what the mirror must not hold: an unknown state, and a body that is not JSON", async () => {
  const { client, db } = await pg();
  // Drizzle wraps the driver error; Postgres' own message, with the constraint name, is the cause.
  await assert.rejects(exportToPostgres(db, [row("bad", { state: "paused" })]), (e) => /violates check constraint "deliveries_mirror_state_check"/.test(String(e.cause?.message)));
  await assert.rejects(exportToPostgres(db, [row("bad2", { body: "not json" })]), /JSON/i);
  assert.equal((await all(db)).length, 0);
  await client.close();
});

test("without the migration the export fails loudly instead of pretending to succeed", async () => {
  const { client, db } = await pg({ migrated: false });
  await assert.rejects(exportToPostgres(db, [row("a")]), /deliveries_mirror|does not exist|relation/i);
  await client.close();
});

test("end to end: rows written by the real ingest path into SQLite are read through Drizzle on D1 and mirrored into Postgres", async () => {
  const d1 = openDb();
  for (const [id, state] of [["e1", "done"], ["e2", "dead"], ["e3", "pending"]]) {
    d1.raw.prepare(`INSERT INTO inbox (webhook_id, type, location_id, body, received_at, state, attempts, next_at) VALUES (?, 'ContactCreate', 'loc_1', ?, ?, ?, 1, ?)`).run(id, JSON.stringify({ webhookId: id }), T0, state, T0);
  }
  const rows = await drizzleD1(d1).select().from(inbox);
  const { client, db } = await pg();
  assert.equal(await exportToPostgres(db, rows), 3);
  const mirrored = (await db.execute(sql`SELECT webhook_id, state FROM deliveries_mirror ORDER BY webhook_id`)).rows;
  assert.deepEqual(mirrored.map((r) => [r.webhook_id, r.state]), [["e1", "done"], ["e2", "dead"], ["e3", "pending"]]);
  await client.close();
});
