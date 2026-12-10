/**
 * PostgreSQL side: a mirror of inbox rows for reporting. D1 stays the source of truth for delivery; this table is written by
 * exportToPostgres (mirror.ts). The SQL migration in drizzle/ is generated from this file with `npm run db:generate`.
 */
import { check, index, integer, jsonb, pgTable, text, timestamp } from "drizzle-orm/pg-core";
import { sql } from "drizzle-orm";

export const deliveriesMirror = pgTable(
  "deliveries_mirror",
  {
    webhookId: text("webhook_id").primaryKey(),
    type: text("type").notNull(),
    locationId: text("location_id"),
    state: text("state").notNull(),
    attempts: integer("attempts").notNull(),
    receivedAt: timestamp("received_at", { withTimezone: true, mode: "date" }).notNull(),
    nextAt: timestamp("next_at", { withTimezone: true, mode: "date" }).notNull(),
    lastError: text("last_error"),
    payload: jsonb("payload").notNull(),
    exportedAt: timestamp("exported_at", { withTimezone: true, mode: "date" }).notNull().defaultNow(),
  },
  (t) => [
    check("deliveries_mirror_state_check", sql`${t.state} IN ('pending', 'claimed', 'done', 'dead')`),
    index("deliveries_mirror_state_received").on(t.state, t.receivedAt),
  ]
);
