// The Drizzle schema (src/schema.ts) must describe schema.sql exactly. The negative tests edit a copy of schema.sql one way at a
// time and require the comparison to report it, so a drift check that cannot fail does not pass for a working one.
import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { diffSchema } from "./schema_drift.mjs";

const SQL = readFileSync(new URL("../schema.sql", import.meta.url), "utf8");

test("src/schema.ts matches schema.sql: columns, types, defaults, keys, index and the state check", () => {
  assert.deepEqual(diffSchema(SQL), []);
});

const DRIFTS = [
  ["a column renamed", (s) => s.replace("location_id TEXT,", "loc_id TEXT,")],
  ["a column added", (s) => s.replace("last_error  TEXT\n", "last_error  TEXT,\n  extra TEXT\n")],
  ["a type changed", (s) => s.replace("received_at INTEGER NOT NULL", "received_at TEXT NOT NULL")],
  ["NOT NULL dropped", (s) => s.replace("type        TEXT NOT NULL", "type        TEXT")],
  ["a default changed", (s) => s.replace("attempts    INTEGER NOT NULL DEFAULT 0", "attempts    INTEGER NOT NULL DEFAULT 1")],
  ["a default dropped", (s) => s.replace("DEFAULT 'pending' ", "")],
  ["the state check gains a value", (s) => s.replace("'done', 'dead')", "'done', 'dead', 'paused')")],
  ["the state check loses a value", (s) => s.replace("'claimed', ", "")],
  ["the index loses a column", (s) => s.replace("inbox (state, next_at)", "inbox (state)")],
  ["the index columns swap", (s) => s.replace("inbox (state, next_at)", "inbox (next_at, state)")],
  ["the index is renamed", (s) => s.replace("inbox_due", "inbox_ready")],
  ["the composite key order swaps", (s) => s.replace("PRIMARY KEY (webhook_id, attempt)", "PRIMARY KEY (attempt, webhook_id)")],
  ["the primary key moves", (s) => s.replace("webhook_id  TEXT PRIMARY KEY,", "webhook_id  TEXT,").replace("type        TEXT NOT NULL,", "type        TEXT NOT NULL PRIMARY KEY,")],
];

for (const [name, edit] of DRIFTS) {
  test(`drift is reported: ${name}`, () => {
    const drifted = edit(SQL);
    assert.notEqual(drifted, SQL, "the edit did not change schema.sql, so this test proves nothing");
    assert.ok(diffSchema(drifted).length > 0);
  });
}
