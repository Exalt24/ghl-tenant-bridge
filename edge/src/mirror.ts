/**
 * exportToPostgres: copy inbox rows into deliveries_mirror, one upsert per webhook id. Running it twice with the same rows
 * changes nothing; running it with a row whose state moved (pending to done) updates that row. Works with any Drizzle
 * PostgreSQL driver (node-postgres, postgres-js, Neon, PGlite): the caller passes the database.
 */
import { sql } from "drizzle-orm";
import type { PgDatabase, PgQueryResultHKT } from "drizzle-orm/pg-core";
import { deliveriesMirror } from "./pg_schema.ts";
import type { InboxRow } from "./schema.ts";

export const EXPORT_CHUNK = 500;

type AnyPg = PgDatabase<PgQueryResultHKT, Record<string, unknown>>;

export async function exportToPostgres(db: AnyPg, rows: readonly InboxRow[]): Promise<number> {
  // One statement may not hit the same key twice ("ON CONFLICT DO UPDATE command cannot affect row a second time"), so the last copy wins.
  const byId = new Map<string, InboxRow>();
  for (const r of rows) byId.set(r.webhookId, r);
  const unique = [...byId.values()];
  for (let i = 0; i < unique.length; i += EXPORT_CHUNK) {
    const chunk = unique.slice(i, i + EXPORT_CHUNK).map((r) => ({
      webhookId: r.webhookId,
      type: r.type,
      locationId: r.locationId,
      state: r.state,
      attempts: r.attempts,
      receivedAt: new Date(r.receivedAt),
      nextAt: new Date(r.nextAt),
      lastError: r.lastError,
      payload: JSON.parse(r.body) as unknown,
    }));
    await db
      .insert(deliveriesMirror)
      .values(chunk)
      .onConflictDoUpdate({
        target: deliveriesMirror.webhookId,
        // Only what changes after a row is stored. type, received_at and the payload never change, so they are not rewritten.
        set: {
          state: sql`excluded.state`,
          attempts: sql`excluded.attempts`,
          nextAt: sql`excluded.next_at`,
          lastError: sql`excluded.last_error`,
          exportedAt: sql`now()`,
        },
      });
  }
  return unique.length;
}
