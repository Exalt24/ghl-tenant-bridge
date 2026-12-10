/**
 * Admin read API and replay routes, mounted on the Hono app in core.ts. Every route here sits behind a bearer ADMIN_TOKEN
 * (Hono's bearerAuth with a constant-time compare); without the secret set the whole API answers 401. The reads go
 * through Drizzle on D1. The webhook hot path in core.ts keeps its own SQL.
 *
 * "Delivery" here means an inbox row (one GoHighLevel webhook), filtered by its state. The per-attempt log is the
 * `attempts` list on the detail route.
 */
import type { Hono } from "hono";
import { bearerAuth } from "hono/bearer-auth";
import { timingSafeEqual } from "hono/utils/buffer";
import { drizzle } from "drizzle-orm/d1";
import { asc, desc, eq } from "drizzle-orm";
import { deliveries, inbox, INBOX_STATES, type InboxState } from "./schema.ts";
import type { Env } from "./core.ts";

const DEFAULT_LIMIT = 50;
const MAX_LIMIT = 100;

const isState = (s: string): s is InboxState => (INBOX_STATES as readonly string[]).includes(s);

const adminAuth = bearerAuth({
  verifyToken: async (token, c) => {
    const expected = (c.env as Env).ADMIN_TOKEN;
    if (!expected) return false; // no secret set: the admin API is off, never open
    return timingSafeEqual(expected, token);
  },
});

export function mountAdmin(app: Hono<{ Bindings: Env }>): void {
  app.use("/deliveries/*", adminAuth); // Hono's /* also matches /deliveries itself (the list route; a test proves it)
  app.use("/replays/*", adminAuth);

  app.get("/deliveries", async (c) => {
    const status = c.req.query("status");
    if (status !== undefined && !isState(status)) return c.json({ error: "bad-status" }, 400);
    const limitRaw = c.req.query("limit");
    let limit = DEFAULT_LIMIT;
    if (limitRaw !== undefined) {
      if (!/^[0-9]+$/.test(limitRaw) || Number(limitRaw) < 1) return c.json({ error: "bad-limit" }, 400);
      limit = Math.min(Number(limitRaw), MAX_LIMIT);
    }
    const rows = await drizzle(c.env.DB)
      .select({
        webhookId: inbox.webhookId,
        type: inbox.type,
        locationId: inbox.locationId,
        state: inbox.state,
        attempts: inbox.attempts,
        receivedAt: inbox.receivedAt,
        nextAt: inbox.nextAt,
        lastError: inbox.lastError,
      })
      .from(inbox)
      .where(status === undefined ? undefined : eq(inbox.state, status as InboxState))
      .orderBy(desc(inbox.receivedAt), asc(inbox.webhookId))
      .limit(limit);
    return c.json({ deliveries: rows });
  });

  app.get("/deliveries/:id", async (c) => {
    const id = c.req.param("id");
    const db = drizzle(c.env.DB);
    const [row] = await db.select().from(inbox).where(eq(inbox.webhookId, id)).limit(1);
    if (!row) return c.json({ error: "not-found" }, 404);
    const attempts = await db.select().from(deliveries).where(eq(deliveries.webhookId, id)).orderBy(asc(deliveries.attempt));
    return c.json({ delivery: row, attempts });
  });

  // Only a dead row is replayed: a pending or claimed row still belongs to the drain and the queue, a done row was delivered.
  app.post("/deliveries/:id/replay", async (c) => {
    if (!c.env.REPLAY_WORKFLOW) return c.json({ error: "replay-not-configured" }, 501);
    const id = c.req.param("id");
    const [row] = await drizzle(c.env.DB).select({ state: inbox.state }).from(inbox).where(eq(inbox.webhookId, id)).limit(1);
    if (!row) return c.json({ error: "not-found" }, 404);
    if (row.state !== "dead") return c.json({ error: "not-dead", state: row.state }, 409);
    const instance = await c.env.REPLAY_WORKFLOW.create({ id: `replay-${crypto.randomUUID()}`, params: { webhookId: id } });
    return c.json({ instanceId: instance.id }, 202);
  });

  app.get("/replays/:instanceId", async (c) => {
    if (!c.env.REPLAY_WORKFLOW) return c.json({ error: "replay-not-configured" }, 501);
    const instanceId = c.req.param("instanceId");
    let status;
    try {
      status = await (await c.env.REPLAY_WORKFLOW.get(instanceId)).status();
    } catch {
      return c.json({ error: "not-found" }, 404);
    }
    return c.json({ instanceId, ...status });
  });
}
