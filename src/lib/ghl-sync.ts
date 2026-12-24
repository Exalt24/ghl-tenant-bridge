/**
 * Pull contacts and opportunities of one sub-account through HighLevel API v2.
 *
 * Idempotent: every row is an upsert on (location_id, HighLevel id).
 * Resumable: the cursor is saved AFTER a page is written, so a run that dies between
 * the two writes the same page again, which the upsert makes harmless.
 *
 * It does not remove rows for records deleted in HighLevel.
 */
import type { SupabaseClient } from "@supabase/supabase-js";

export const GHL_API = "https://services.leadconnectorhq.com";

export type Resource = "contacts" | "opportunities";
type Json = Record<string, unknown>;

export interface GhlClientOptions {
  token: string;
  baseUrl?: string;
  version?: string;
  fetch?: typeof fetch;
  sleep?: (ms: number) => Promise<void>;
  maxTries?: number;
}

export function createGhlClient(opts: GhlClientOptions) {
  const base = opts.baseUrl ?? GHL_API;
  const doFetch = opts.fetch ?? fetch;
  const sleep = opts.sleep ?? ((ms: number) => new Promise<void>((r) => setTimeout(r, ms)));
  const maxTries = opts.maxTries ?? 4;

  /** 429 and 5xx are retried; any other refusal is final, since a retry cannot fix it. */
  return async function request(method: "GET" | "POST", path: string, body?: Json): Promise<Json> {
    for (let attempt = 1; ; attempt++) {
      const res = await doFetch(base + path, {
        method,
        headers: {
          Authorization: `Bearer ${opts.token}`,
          Version: opts.version ?? "2021-07-28",
          Accept: "application/json",
          ...(body ? { "Content-Type": "application/json" } : {}),
        },
        body: body ? JSON.stringify(body) : undefined,
      });
      if (res.ok) return (await res.json()) as Json;
      const retryable = res.status === 429 || res.status >= 500;
      if (!retryable || attempt >= maxTries) {
        throw new Error(`HighLevel ${method} ${path.split("?")[0]} answered ${res.status}`);
      }
      const after = Number(res.headers.get("retry-after"));
      await sleep(after > 0 ? after * 1000 : 1000 * 2 ** attempt);
    }
  };
}

export type GhlRequest = ReturnType<typeof createGhlClient>;

const text = (v: unknown): string | null => (typeof v === "string" && v !== "" ? v : null);

export function contactRow(c: Json, orgId: string, locationId: string) {
  return {
    org_id: orgId,
    location_id: locationId,
    ghl_contact_id: c.id as string,
    first_name: text(c.firstName),
    last_name: text(c.lastName),
    email: text(c.email),
    phone: text(c.phone),
    tags: Array.isArray(c.tags) ? (c.tags as string[]) : [],
    raw: c,
    synced_at: new Date().toISOString(),
  };
}

export function opportunityRow(o: Json, orgId: string, locationId: string) {
  return {
    org_id: orgId,
    location_id: locationId,
    ghl_opportunity_id: o.id as string,
    ghl_contact_id: text(o.contactId),
    pipeline_id: text(o.pipelineId),
    pipeline_stage_id: text(o.pipelineStageId),
    name: text(o.name),
    status: text(o.status),
    monetary_value: typeof o.monetaryValue === "number" ? o.monetaryValue : null,
    raw: o,
    synced_at: new Date().toISOString(),
  };
}

interface Page {
  items: Json[];
  /** null when this was the last page. */
  next: Json | null;
}

async function fetchPage(
  request: GhlRequest,
  resource: Resource,
  locationId: string,
  cursor: Json | null,
  pageSize: number
): Promise<Page> {
  if (resource === "contacts") {
    const res = await request("POST", "/contacts/search", {
      locationId,
      pageLimit: pageSize,
      ...(cursor ? { searchAfter: cursor.searchAfter } : {}),
    });
    const items = (res.contacts as Json[] | undefined) ?? [];
    const after = items.at(-1)?.searchAfter;
    return { items, next: items.length === pageSize && after ? { searchAfter: after } : null };
  }
  const query = new URLSearchParams({ location_id: locationId, limit: String(pageSize) });
  if (cursor) {
    query.set("startAfter", String(cursor.startAfter));
    query.set("startAfterId", String(cursor.startAfterId));
  }
  const res = await request("GET", `/opportunities/search?${query}`);
  const items = (res.opportunities as Json[] | undefined) ?? [];
  const meta = (res.meta as Json | undefined) ?? {};
  const more = items.length === pageSize && meta.startAfter != null && meta.startAfterId != null;
  return {
    items,
    next: more ? { startAfter: meta.startAfter, startAfterId: meta.startAfterId } : null,
  };
}

export interface SyncOptions {
  db: SupabaseClient;
  request: GhlRequest;
  locationId: string;
  resource: Resource;
  pageSize?: number;
  /** Stop after this many pages and keep the cursor, to be continued by the next run. */
  maxPages?: number;
}

export interface SyncResult {
  resource: Resource;
  resumed: boolean;
  pages: number;
  rows: number;
  complete: boolean;
}

export async function syncResource(opts: SyncOptions): Promise<SyncResult> {
  const { db, request, locationId, resource } = opts;
  const pageSize = opts.pageSize ?? 100;
  const maxPages = opts.maxPages ?? Infinity;

  // The tenant comes from our own mapping, never from the API answer.
  const mapping = await db
    .from("ghl_locations")
    .select("org_id")
    .eq("location_id", locationId)
    .maybeSingle();
  if (mapping.error) throw new Error("tenant lookup failed: " + mapping.error.message);
  if (!mapping.data) throw new Error(`location ${locationId} is not mapped to an organisation`);
  const orgId = mapping.data.org_id as string;

  const state = await db
    .from("ghl_sync_state")
    .select("cursor, completed_at")
    .eq("location_id", locationId)
    .eq("resource", resource)
    .maybeSingle();
  if (state.error) throw new Error("sync state read failed: " + state.error.message);

  let cursor = (state.data?.cursor as Json | null) ?? null;
  const result: SyncResult = { resource, resumed: cursor !== null, pages: 0, rows: 0, complete: false };
  const table = resource === "contacts" ? "ghl_contacts" : "ghl_opportunities";
  const conflict = resource === "contacts" ? "location_id,ghl_contact_id" : "location_id,ghl_opportunity_id";
  const toRow = resource === "contacts" ? contactRow : opportunityRow;

  while (result.pages < maxPages) {
    const page = await fetchPage(request, resource, locationId, cursor, pageSize);

    const foreign = page.items.find((i) => i.locationId !== locationId);
    if (foreign) throw new Error("HighLevel returned a record of another location, nothing written");
    if (page.next && JSON.stringify(page.next) === JSON.stringify(cursor)) {
      throw new Error("HighLevel returned the same cursor twice, stopping");
    }

    if (page.items.length > 0) {
      const { error } = await db
        .from(table)
        .upsert(page.items.map((i) => toRow(i, orgId, locationId)), { onConflict: conflict });
      if (error) throw new Error(`${table} upsert failed: ${error.message}`);
    }

    cursor = page.next;
    const now = new Date().toISOString();
    const saved = await db.from("ghl_sync_state").upsert(
      {
        location_id: locationId,
        resource,
        cursor,
        updated_at: now,
        ...(cursor ? {} : { completed_at: now }),
      },
      { onConflict: "location_id,resource" }
    );
    if (saved.error) throw new Error("sync state write failed: " + saved.error.message);

    result.pages++;
    result.rows += page.items.length;
    if (!cursor) {
      result.complete = true;
      break;
    }
  }
  return result;
}
