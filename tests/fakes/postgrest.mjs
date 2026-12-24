/**
 * A stand-in for the few PostgREST requests the sync and the webhook route make, over
 * real HTTP, so the real supabase-js client is what gets exercised. Unique keys are
 * the ones the migrations declare. `failNext` injects a 500 for one matching request.
 */
import http from "node:http";

const KEYS = {
  ghl_locations: ["location_id"],
  ghl_contacts: ["location_id", "ghl_contact_id"],
  ghl_opportunities: ["location_id", "ghl_opportunity_id"],
  ghl_sync_state: ["location_id", "resource"],
  webhook_events: ["provider", "event_id"],
};

export async function fakePostgrest() {
  const tables = Object.fromEntries(Object.keys(KEYS).map((t) => [t, []]));
  const failures = [];

  const server = http.createServer(async (req, res) => {
    let raw = "";
    for await (const chunk of req) raw += chunk;
    const url = new URL(req.url, "http://x");
    const table = url.pathname.replace("/rest/v1/", "");
    const send = (status, body) => {
      res.writeHead(status, { "Content-Type": "application/json" });
      res.end(body === undefined ? "" : JSON.stringify(body));
    };
    const rows = tables[table];
    if (!rows) return send(404, { message: "no such table " + table });

    const i = failures.findIndex((f) => f.table === table && f.method === req.method);
    if (i >= 0) {
      failures.splice(i, 1);
      return send(500, { code: "XX000", message: "injected failure" });
    }

    const filters = [...url.searchParams].filter(([k]) => !["select", "on_conflict", "columns"].includes(k));
    const match = (row) =>
      filters.every(([col, f]) => {
        const [op, ...rest] = f.split(".");
        const want = rest.join(".");
        if (op === "eq") return String(row[col]) === want;
        if (op === "lt") return String(row[col]) < want;
        throw new Error("filter not supported: " + op);
      });
    const wantsRows = (req.headers.prefer ?? "").includes("return=representation");

    if (req.method === "GET") return send(200, rows.filter(match).map((r) => structuredClone(r)));
    if (req.method === "PATCH") {
      const hit = rows.filter(match);
      for (const r of hit) Object.assign(r, JSON.parse(raw));
      return wantsRows ? send(200, hit) : send(204);
    }
    if (req.method === "DELETE") {
      tables[table] = rows.filter((r) => !match(r));
      return send(204);
    }
    if (req.method === "POST") {
      const body = [JSON.parse(raw)].flat();
      const merge = (req.headers.prefer ?? "").includes("resolution=merge-duplicates");
      const key = (url.searchParams.get("on_conflict")?.split(",")) ?? KEYS[table];
      const same = (a, b) => key.every((k) => a[k] === b[k]);
      // one statement: either every row of the batch lands or none does
      const next = rows.map((r) => ({ ...r }));
      for (const row of body) {
        const at = next.findIndex((r) => same(r, row));
        if (at >= 0 && !merge) return send(409, { code: "23505", message: "duplicate key" });
        if (at >= 0) Object.assign(next[at], row);
        else next.push({ ...(table === "webhook_events" ? { attempts: 0, received_at: new Date().toISOString() } : {}), ...row });
      }
      tables[table] = next;
      return send(201);
    }
    send(405, {});
  });

  await new Promise((r) => server.listen(0, "127.0.0.1", r));
  return {
    url: `http://127.0.0.1:${server.address().port}`,
    tables,
    failNext: (method, table) => failures.push({ method, table }),
    clearFailures: () => (failures.length = 0),
    close: () => new Promise((r) => { server.closeAllConnections(); server.close(r); }),
  };
}
