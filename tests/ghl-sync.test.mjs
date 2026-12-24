/**
 * Pull sync tests: a stand-in HighLevel, a stand-in PostgREST, the real supabase-js.
 * The request and response shapes are the ones the sandbox answered with.
 *
 * Run: node tests/ghl-sync.test.mjs
 */
import assert from "node:assert/strict";
import { createClient } from "@supabase/supabase-js";
import { load } from "./helpers/src-alias.mjs";
import { fakePostgrest } from "./fakes/postgrest.mjs";

const { createGhlClient, syncResource } = await load("lib/ghl-sync.ts");

/** Records carry a sequence number that plays the part of HighLevel's sort key. */
function fakeHighLevel() {
  const world = { contacts: [], opportunities: [], descending: false, fail: [], calls: [] };
  const page = (list, locationId, after, limit) =>
    list
      .filter((r) => r.locationId === locationId)
      .sort((a, b) => (world.descending ? b.seq - a.seq : a.seq - b.seq))
      .filter((r) => after === null || (world.descending ? r.seq < after : r.seq > after))
      .slice(0, limit);
  const json = (status, body, headers) => new Response(JSON.stringify(body), { status, headers });

  world.fetch = async (url, init) => {
    const u = new URL(url);
    world.calls.push({ method: init.method, path: u.pathname, auth: init.headers.Authorization, version: init.headers.Version });
    const failure = world.fail.shift();
    if (failure) return json(failure, { message: "injected" });
    if (u.pathname === "/contacts/search") {
      const b = JSON.parse(init.body);
      const hit = page(world.contacts, b.locationId, b.searchAfter?.[0] ?? null, b.pageLimit);
      return json(200, { contacts: hit.map(({ seq, ...c }) => ({ ...c, searchAfter: [seq, c.id] })), total: hit.length });
    }
    const after = u.searchParams.get("startAfter");
    const hit = page(world.opportunities, u.searchParams.get("location_id"), after === null ? null : Number(after), Number(u.searchParams.get("limit")));
    const last = hit.at(-1);
    return json(200, {
      opportunities: hit.map(({ seq, ...o }) => o),
      meta: { startAfter: last?.seq ?? null, startAfterId: last?.id ?? null },
    });
  };
  return world;
}

const LOC = { a: "locA", b: "locB" };
const ORG = { locA: "org-a", locB: "org-b" };
const idColumn = { contacts: "ghl_contact_id", opportunities: "ghl_opportunity_id" };
const table = { contacts: "ghl_contacts", opportunities: "ghl_opportunities" };

async function setup() {
  const pg = await fakePostgrest();
  for (const [location_id, org_id] of Object.entries(ORG)) pg.tables.ghl_locations.push({ location_id, org_id });
  const db = createClient(pg.url, "test-key", { auth: { persistSession: false } });
  const hl = fakeHighLevel();
  const request = createGhlClient({ token: "tok", fetch: hl.fetch, sleep: async () => {} });
  const run = (resource, extra = {}) => syncResource({ db, request, locationId: LOC.a, resource, pageSize: 2, ...extra });
  return { pg, db, hl, run };
}

const contact = (seq, locationId = LOC.a, name = "n" + seq) => ({ seq, id: "c" + seq, locationId, firstName: name, tags: ["t"] });
const opp = (seq, locationId = LOC.a) => ({ seq, id: "o" + seq, locationId, contactId: "c" + seq, name: "deal" + seq, status: "open", monetaryValue: seq });

let pass = 0;
let failed = 0;
async function test(name, fn) {
  const ctx = await setup();
  try {
    await fn(ctx);
    pass++;
    console.log("  PASS  " + name);
  } catch (e) {
    failed++;
    console.log("  FAIL  " + name + "\n        " + e.message.split("\n")[0]);
  } finally {
    await ctx.pg.close();
  }
}

await test("pulls every page of contacts into the mapped organisation", async ({ pg, hl, run }) => {
  hl.contacts.push(...[1, 2, 3, 4, 5].map((n) => contact(n)), contact(9, LOC.b));
  const r = await run("contacts");
  assert.deepEqual([r.rows, r.pages, r.complete, r.resumed], [5, 3, true, false]);
  assert.deepEqual(pg.tables.ghl_contacts.map((c) => c.ghl_contact_id).sort(), ["c1", "c2", "c3", "c4", "c5"]);
  assert.ok(pg.tables.ghl_contacts.every((c) => c.org_id === "org-a" && c.first_name && c.tags[0] === "t"));
  assert.equal(hl.calls[0].auth, "Bearer tok");
  assert.equal(hl.calls[0].version, "2021-07-28");
});

await test("pulls opportunities with their pipeline fields", async ({ pg, hl, run }) => {
  hl.opportunities.push(opp(1), opp(2), opp(3));
  const r = await run("opportunities");
  assert.deepEqual([r.rows, r.complete], [3, true]);
  const row = pg.tables.ghl_opportunities.find((o) => o.ghl_opportunity_id === "o3");
  assert.deepEqual([row.ghl_contact_id, row.monetary_value, row.status, row.name], ["c3", 3, "open", "deal3"]);
});

await test("a second pull adds nothing and picks up an edit", async ({ pg, hl, run }) => {
  hl.contacts.push(contact(1), contact(2), contact(3));
  await run("contacts");
  hl.contacts[1].firstName = "renamed";
  await run("contacts");
  assert.equal(pg.tables.ghl_contacts.length, 3);
  assert.equal(pg.tables.ghl_contacts.find((c) => c.ghl_contact_id === "c2").first_name, "renamed");
});

await test("stopped after one page, the next run continues from the cursor", async ({ pg, hl, run }) => {
  hl.contacts.push(...[1, 2, 3, 4, 5].map((n) => contact(n)));
  const first = await run("contacts", { maxPages: 1 });
  assert.deepEqual([first.rows, first.complete], [2, false]);
  assert.deepEqual(pg.tables.ghl_sync_state[0].cursor, { searchAfter: [2, "c2"] });
  const second = await run("contacts");
  assert.deepEqual([second.rows, second.resumed, second.complete], [3, true, true]);
  assert.equal(pg.tables.ghl_contacts.length, 5);
  assert.equal(pg.tables.ghl_sync_state[0].cursor, null);
});

await test("a failed row write leaves the cursor where it was", async ({ pg, hl, run }) => {
  hl.contacts.push(...[1, 2, 3, 4].map((n) => contact(n)));
  await run("contacts", { maxPages: 1 });
  pg.failNext("POST", "ghl_contacts");
  await assert.rejects(run("contacts"), /upsert failed/);
  assert.deepEqual(pg.tables.ghl_sync_state[0].cursor, { searchAfter: [2, "c2"] });
  await run("contacts");
  assert.equal(pg.tables.ghl_contacts.length, 4);
});

await test("429 and 500 are retried", async ({ hl, run }) => {
  hl.contacts.push(contact(1));
  hl.fail.push(429, 500);
  assert.equal((await run("contacts")).rows, 1);
  assert.equal(hl.calls.length, 3);
});

await test("a refused token is not retried", async ({ pg, hl, run }) => {
  hl.fail.push(401);
  await assert.rejects(run("contacts"), /answered 401/);
  assert.equal(hl.calls.length, 1);
  assert.equal(pg.tables.ghl_contacts.length, 0);
});

await test("retries end after four tries", async ({ hl, run }) => {
  hl.fail.push(500, 500, 500, 500, 500);
  await assert.rejects(run("contacts"), /answered 500/);
  assert.equal(hl.calls.length, 4);
});

await test("an unmapped location is refused before HighLevel is called", async ({ hl, run }) => {
  await assert.rejects(run("contacts", { locationId: "stranger" }), /not mapped/);
  assert.equal(hl.calls.length, 0);
});

await test("a record of another location is never written", async ({ pg, hl, run }) => {
  hl.contacts.push(contact(1));
  const real = hl.fetch;
  hl.fetch = async (u, i) => {
    const body = await (await real(u, i)).json();
    body.contacts[0].locationId = LOC.b;
    return new Response(JSON.stringify(body));
  };
  const request = createGhlClient({ token: "t", fetch: hl.fetch });
  await assert.rejects(run("contacts", { request }), /another location/);
  assert.equal(pg.tables.ghl_contacts.length, 0);
});

await test("a cursor that does not move stops the pull", async ({ hl, run }) => {
  const request = async () => ({ contacts: [1, 2].map((n) => ({ ...contact(n), searchAfter: [1, "x"] })) });
  await assert.rejects(run("contacts", { request, maxPages: 10 }), /same cursor/);
});

/**
 * Random worlds. Page size, sort order, run length, HighLevel failures, database
 * failures at either write, records added and edited between runs, and a second
 * location with look-alike records all vary together.
 */
const SEEDS = Number(process.env.SYNC_SEEDS ?? 30);
await test(`${SEEDS} random worlds hold the rules`, async () => {
  for (let seed = 1; seed <= SEEDS; seed++) {
    let s = seed;
    const rnd = (n) => ((s = (s * 48271) % 2147483647), s % n);
    const { pg, hl, run } = await setup();
    const resource = rnd(2) ? "contacts" : "opportunities";
    const make = resource === "contacts" ? contact : opp;
    const pageSize = 1 + rnd(4);
    hl.descending = rnd(2) === 1;
    let seq = 0;
    const add = (n) => { for (let i = 0; i < n; i++) hl[resource].push(make(++seq, rnd(4) ? LOC.a : LOC.b)); };
    add(rnd(14));
    const why = (m) => `seed ${seed} (${resource}, page ${pageSize}, ${hl.descending ? "desc" : "asc"}): ${m}`;
    const stored = () => pg.tables[table[resource]];
    const mine = () => hl[resource].filter((r) => r.locationId === LOC.a);

    for (let step = 0; step < 8; step++) {
      const chaos = rnd(6);
      if (chaos === 0) hl.fail.push(401);
      if (chaos === 1) pg.failNext("POST", table[resource]);
      if (chaos === 2) pg.failNext("POST", "ghl_sync_state");
      if (chaos === 3) add(1 + rnd(3));
      if (chaos === 4 && mine().length) mine()[rnd(mine().length)].name = "edit" + step;
      const atStart = new Set(mine().map((r) => r.id));
      let result = null;
      try { result = await run(resource, { pageSize, maxPages: 1 + rnd(4) }); } catch { /* the next step resumes */ }
      hl.fail.length = 0;
      pg.clearFailures();

      const ids = stored().map((r) => r[idColumn[resource]]);
      assert.equal(new Set(ids).size, ids.length, why("a row was written twice"));
      assert.ok(stored().every((r) => r.location_id === LOC.a && r.org_id === "org-a"), why("wrong tenant"));
      // a saved cursor never gets ahead of what was written
      const cursor = pg.tables.ghl_sync_state[0]?.cursor;
      if (cursor) {
        const at = cursor.searchAfter?.[0] ?? cursor.startAfter;
        const behind = mine().filter((r) => atStart.has(r.id) && (hl.descending ? r.seq >= at : r.seq <= at));
        // records added during an earlier pause can sort behind the cursor in either order; they arrive on the next full pull
        if (!hl.descending) assert.ok(behind.every((r) => ids.includes(r.id)), why("cursor passed an unwritten record"));
      }
      if (result?.complete && !result.resumed) {
        assert.ok([...atStart].every((id) => ids.includes(id)), why("a complete pull missed a record"));
      }
    }

    // drain whatever was interrupted, then one clean pull: the table equals HighLevel
    await run(resource, { pageSize });
    await run(resource, { pageSize });
    assert.deepEqual(stored().map((r) => r[idColumn[resource]]).sort(), mine().map((r) => r.id).sort(), why("rows differ"));
    for (const r of mine()) {
      const row = stored().find((x) => x[idColumn[resource]] === r.id);
      assert.equal(row.raw.name, r.name, why("stale edit on " + r.id));
    }
    await pg.close();
  }
});

console.log(`\n${pass} passed, ${failed} failed`);
process.exit(failed ? 1 : 0);
