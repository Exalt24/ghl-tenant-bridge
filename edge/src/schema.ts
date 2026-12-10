/**
 * Drizzle description of the D1 tables in schema.sql. schema.sql stays the file a deploy applies; this file only gives the
 * admin reads typed columns. test/drizzle_schema.test.mjs fails when the two disagree (a column, a type, a default, a
 * primary key, an index or the state check).
 */
import { check, index, integer, primaryKey, sqliteTable, text } from "drizzle-orm/sqlite-core";
import { sql } from "drizzle-orm";

export const INBOX_STATES = ["pending", "claimed", "done", "dead"] as const;
export type InboxState = (typeof INBOX_STATES)[number];

export const inbox = sqliteTable(
  "inbox",
  {
    webhookId: text("webhook_id").primaryKey(),
    type: text("type").notNull(),
    locationId: text("location_id"),
    body: text("body").notNull(),
    receivedAt: integer("received_at").notNull(),
    state: text("state", { enum: INBOX_STATES }).notNull().default("pending"),
    attempts: integer("attempts").notNull().default(0),
    nextAt: integer("next_at").notNull(),
    claimUntil: integer("claim_until"),
    lastError: text("last_error"),
  },
  (t) => [
    check("inbox_state_check", sql`${t.state} IN ('pending', 'claimed', 'done', 'dead')`),
    index("inbox_due").on(t.state, t.nextAt),
  ]
);

export const deliveries = sqliteTable(
  "deliveries",
  {
    webhookId: text("webhook_id").notNull(),
    attempt: integer("attempt").notNull(),
    at: integer("at").notNull(),
    status: integer("status"),
    ok: integer("ok").notNull(),
  },
  (t) => [primaryKey({ columns: [t.webhookId, t.attempt] })]
);

export type InboxRow = typeof inbox.$inferSelect;
