/**
 * The steps of the replay of one dead inbox row, kept apart from the Workflow class so Node can run them (the class needs
 * the `cloudflare:workers` module, which only exists in workerd).
 *
 *   load row  ->  forward to the sink (retried with exponential backoff by the Workflow engine)  ->  mark done, or leave dead
 *
 * Every forward attempt is logged in `deliveries` with the next attempt number, the same log the cron drain writes, so a
 * replay is visible in GET /deliveries/:id. The sink call carries the same Idempotency-Key as the first delivery.
 */
import { drizzle } from "drizzle-orm/d1";
import { eq } from "drizzle-orm";
import { inbox } from "./schema.ts";
import { RETRYABLE_4XX, type Env } from "./core.ts";

/** Retry policy for the forward step: up to 3 retries after the first try, waiting 1 s, 2 s, 4 s. */
export const REPLAY_RETRY = { limit: 3, delay: "1 second", backoff: "exponential" } as const;
export const REPLAY_STEP_TIMEOUT = "30 seconds";

export interface ReplayRow {
  webhookId: string;
  body: string;
  state: string;
}

/** A sink answer that is not 2xx. `permanent` means a 4xx about the payload, which another try cannot fix. */
export class SinkRejected extends Error {
  permanent: boolean;
  constructor(message: string, permanent: boolean) {
    super(message);
    this.permanent = permanent;
  }
}

export async function loadRow(env: Env, webhookId: string): Promise<ReplayRow | null> {
  const [row] = await drizzle(env.DB)
    .select({ webhookId: inbox.webhookId, body: inbox.body, state: inbox.state })
    .from(inbox)
    .where(eq(inbox.webhookId, webhookId))
    .limit(1);
  return row ?? null;
}

/** One forward attempt. Logs it, returns the sink status on 2xx, throws SinkRejected otherwise. */
export async function forwardOnce(env: Env, row: ReplayRow, now: number): Promise<{ status: number }> {
  let status: number | null = null;
  let error = "";
  try {
    const res = await fetch(env.SINK_URL, {
      method: "POST",
      headers: {
        "content-type": "application/json",
        "idempotency-key": row.webhookId,
        ...(env.SINK_TOKEN ? { authorization: `Bearer ${env.SINK_TOKEN}` } : {}),
      },
      body: row.body,
      signal: AbortSignal.timeout(8000),
    });
    status = res.status;
    if (!res.ok) error = `sink answered ${status}`;
  } catch (e) {
    error = e instanceof Error ? e.message : "fetch failed";
  }
  const ok = error === "";
  await env.DB.prepare(
    `INSERT INTO deliveries (webhook_id, attempt, at, status, ok)
     SELECT ?, COALESCE(MAX(attempt), 0) + 1, ?, ?, ? FROM deliveries WHERE webhook_id = ?`
  )
    .bind(row.webhookId, now, status, ok ? 1 : 0, row.webhookId)
    .run();
  if (ok) return { status: status as number };
  const permanent = status !== null && status >= 400 && status < 500 && !RETRYABLE_4XX.has(status);
  throw new SinkRejected(error, permanent);
}

/** Records the end of a replay. Only a row that is still dead is touched, so a row finished some other way is left alone. */
export async function markResult(env: Env, webhookId: string, outcome: { ok: true } | { ok: false; error: string }): Promise<"done" | "dead"> {
  const attemptsSoFar = `(SELECT COALESCE(MAX(attempt), 0) FROM deliveries WHERE webhook_id = ?)`;
  if (outcome.ok) {
    await env.DB.prepare(
      `UPDATE inbox SET state = 'done', last_error = NULL, claim_until = NULL, attempts = ${attemptsSoFar} WHERE webhook_id = ? AND state = 'dead'`
    )
      .bind(webhookId, webhookId)
      .run();
    return "done";
  }
  await env.DB.prepare(`UPDATE inbox SET last_error = ?, attempts = ${attemptsSoFar} WHERE webhook_id = ? AND state = 'dead'`)
    .bind(outcome.error, webhookId, webhookId)
    .run();
  return "dead";
}

/** The slice of the Workflows step object this file needs. The real one is WorkflowStep from workerd. */
export interface StepLike {
  do<T>(name: string, fn: () => Promise<T>): Promise<T>;
  do<T>(name: string, config: { retries?: { limit: number; delay: string | number; backoff?: string }; timeout?: string | number }, fn: () => Promise<T>): Promise<T>;
}

export interface ReplayResult {
  webhookId: string;
  state: "done" | "dead";
  error?: string;
}

/**
 * The orchestration. `NonRetryable` is the runtime's NonRetryableError (passed in so this file loads under Node): throwing it
 * from a step tells the engine not to retry that step.
 */
export async function runReplay(env: Env, webhookId: string, step: StepLike, NonRetryable: new (message: string) => Error): Promise<ReplayResult> {
  const row = await step.do("load row", async () => {
    const r = await loadRow(env, webhookId);
    if (!r) throw new NonRetryable(`no inbox row ${webhookId}`);
    if (r.state !== "dead") throw new NonRetryable(`row is ${r.state}, only a dead row is replayed`);
    return r;
  });

  let outcome: { ok: true } | { ok: false; error: string };
  try {
    await step.do("forward to sink", { retries: REPLAY_RETRY, timeout: REPLAY_STEP_TIMEOUT }, async () => {
      try {
        return await forwardOnce(env, row, Date.now());
      } catch (e) {
        if (e instanceof SinkRejected && e.permanent) throw new NonRetryable(e.message);
        throw e;
      }
    });
    outcome = { ok: true };
  } catch (e) {
    // Retries are used up (or the sink refused the payload for good). The row stays dead and says why.
    outcome = { ok: false, error: e instanceof Error ? e.message : "forward failed" };
  }

  const state = await step.do("mark row", async () => markResult(env, webhookId, outcome));
  return outcome.ok ? { webhookId, state } : { webhookId, state, error: outcome.error };
}
