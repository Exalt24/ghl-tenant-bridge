/**
 * The webhook route itself, called with real Request objects, against a stand-in
 * PostgREST. Signed deliveries use a throwaway Ed25519 key with the real verifier.
 *
 * Run: node tests/webhook-route.test.mjs
 */
import assert from "node:assert/strict";
import crypto from "node:crypto";
import { fakePostgrest } from "./fakes/postgrest.mjs";

const { publicKey, privateKey } = crypto.generateKeyPairSync("ed25519");
process.env.TEST_GHL_PUBLIC_KEY = publicKey.export({ type: "spki", format: "pem" });
process.env.GHL_WORKFLOW_SECRET = "workflow-test-secret";
const pg = await fakePostgrest();
process.env.NEXT_PUBLIC_SUPABASE_URL = pg.url;
process.env.SUPABASE_SERVICE_ROLE_KEY = "test-key";
console.warn = () => {};

const { load } = await import("./helpers/src-alias.mjs");
const { POST, GET } = await load("app/api/webhooks/ghl/route.ts");

const sign = (raw) => crypto.sign(null, Buffer.from(raw), privateKey).toString("base64");
async function send(body, { headers, raw } = {}) {
  const text = raw ?? JSON.stringify(body);
  const res = await POST(new Request("http://bridge.test/api/webhooks/ghl", {
    method: "POST",
    body: text,
    headers: headers ?? { "x-ghl-signature": sign(text) },
  }));
  return { status: res.status, body: await res.json() };
}

let n = 0;
const event = (over = {}) => ({
  type: "ContactCreate",
  webhookId: "wh-" + ++n,
  timestamp: new Date().toISOString(),
  locationId: "locA",
  id: "c1",
  firstName: "Ana",
  email: "ana@example.com",
  tags: ["lead"],
  ...over,
});

let pass = 0;
let failed = 0;
async function test(name, fn) {
  for (const rows of Object.values(pg.tables)) rows.length = 0;
  pg.clearFailures();
  pg.tables.ghl_locations.push({ location_id: "locA", org_id: "org-a" });
  try {
    await fn();
    pass++;
    console.log("  PASS  " + name);
  } catch (e) {
    failed++;
    console.log("  FAIL  " + name + "\n        " + e.message.split("\n")[0]);
  }
}
const contacts = () => pg.tables.ghl_contacts;
const opps = () => pg.tables.ghl_opportunities;
const ledger = () => pg.tables.webhook_events;

await test("a signed contact event is applied and ledgered", async () => {
  const r = await send(event());
  assert.deepEqual([r.status, r.body.status], [200, "processed"]);
  assert.deepEqual([contacts()[0].ghl_contact_id, contacts()[0].org_id, contacts()[0].first_name], ["c1", "org-a", "Ana"]);
  assert.deepEqual([ledger()[0].status, ledger()[0].signature_alg], ["processed", "ed25519"]);
});

await test("a signature over different bytes is refused and nothing is written", async () => {
  const body = JSON.stringify(event());
  const r = await send(null, { raw: body.replace("Ana", "Eve"), headers: { "x-ghl-signature": sign(body) } });
  assert.equal(r.status, 401);
  assert.equal(ledger().length + contacts().length, 0);
});

await test("a bad signature does not fall back to the shared secret", async () => {
  const r = await send(event(), { headers: { "x-ghl-signature": "AAAA", "x-bridge-secret": "workflow-test-secret" } });
  assert.equal(r.status, 401);
});

await test("the legacy header is refused", async () => {
  const r = await send(event(), { headers: { "x-wh-signature": "AAAA" } });
  assert.equal(r.status, 401);
  assert.equal(ledger().length, 0);
});

await test("no credential and a wrong secret are refused", async () => {
  assert.equal((await send(event(), { headers: {} })).status, 401);
  assert.equal((await send(event(), { headers: { "x-bridge-secret": "nope" } })).status, 401);
  assert.equal(ledger().length, 0);
});

await test("the workflow secret lets an untyped contact delivery in", async () => {
  const r = await send({ id: "c7", locationId: "locA", email: "w@example.com" }, { headers: { "x-bridge-secret": "workflow-test-secret" } });
  assert.equal(r.status, 200);
  assert.equal(contacts()[0].ghl_contact_id, "c7");
  assert.equal(ledger()[0].signature_alg, "workflow-shared-secret");
});

await test("malformed JSON, no event id and no location are each 400", async () => {
  assert.equal((await send(null, { raw: "{nope" })).status, 400);
  assert.equal((await send({ locationId: "locA" })).status, 400);
  assert.equal((await send({ webhookId: "x", id: "c1" })).status, 400);
  assert.equal(ledger().length, 0);
});

await test("an old timestamp is refused", async () => {
  const r = await send(event({ timestamp: new Date(Date.now() - 6 * 60_000).toISOString() }));
  assert.equal(r.status, 401);
  assert.equal(ledger().length, 0);
});

await test("an unmapped location is acknowledged and writes nothing", async () => {
  const r = await send(event({ locationId: "stranger" }));
  assert.equal(r.status, 202);
  assert.equal(ledger().length + contacts().length, 0);
});

await test("an org named in the payload is ignored", async () => {
  await send(event({ org_id: "org-evil", contact: undefined }));
  assert.equal(contacts()[0].org_id, "org-a");
});

await test("a replay of a processed event is a duplicate and writes once", async () => {
  const e = event();
  await send(e);
  contacts()[0].first_name = "changed since";
  const r = await send(e);
  assert.deepEqual([r.status, r.body.status], [200, "duplicate"]);
  assert.equal(contacts()[0].first_name, "changed since");
  assert.equal(ledger().length, 1);
});

await test("two deliveries at once apply one", async () => {
  const e = event();
  const results = await Promise.all([send(e), send(e)]);
  assert.equal(results.filter((r) => r.body.status === "processed").length, 1);
  assert.equal(contacts().length, 1);
});

await test("a failed apply is retried by the next delivery, not called a duplicate", async () => {
  const e = event();
  pg.failNext("POST", "ghl_contacts");
  const first = await send(e);
  assert.deepEqual([first.status, first.body.status, ledger()[0].status], [500, "retry", "failed"]);
  const second = await send(e);
  assert.deepEqual([second.status, second.body.status], [200, "processed"]);
  assert.equal(contacts().length, 1);
});

await test("the fifth failure is dead-lettered and later deliveries stop", async () => {
  const e = event();
  let last;
  for (let i = 0; i < 5; i++) {
    pg.failNext("POST", "ghl_contacts");
    last = await send(e);
  }
  assert.deepEqual([last.status, last.body.status, ledger()[0].status], [200, "dead-letter", "dead"]);
  assert.equal((await send(e)).body.status, "duplicate");
  assert.equal(contacts().length, 0);
});

await test("an event still being applied answers 503, a stale one is taken over", async () => {
  const e = event();
  ledger().push({ provider: "ghl", event_id: e.webhookId, status: "received", attempts: 0, received_at: new Date().toISOString() });
  assert.equal((await send(e)).status, 503);
  assert.equal(contacts().length, 0);
  ledger()[0].received_at = new Date(Date.now() - 120_000).toISOString();
  assert.equal((await send(e)).body.status, "processed");
  assert.equal(contacts().length, 1);
});

await test("an opportunity event writes an opportunity and no contact", async () => {
  await send(event({ type: "OpportunityCreate", id: "o1", contactId: "c1", name: "Roof", status: "open", monetaryValue: 40 }));
  assert.equal(contacts().length, 0);
  assert.deepEqual([opps()[0].ghl_opportunity_id, opps()[0].ghl_contact_id, opps()[0].monetary_value], ["o1", "c1", 40]);
});

await test("delete events remove the matching row only", async () => {
  await send(event());
  await send(event({ id: "c2" }));
  await send(event({ type: "OpportunityCreate", id: "o1" }));
  await send(event({ type: "ContactDelete" }));
  await send(event({ type: "OpportunityDelete", id: "o1" }));
  assert.deepEqual(contacts().map((c) => c.ghl_contact_id), ["c2"]);
  assert.equal(opps().length, 0);
});

await test("another kind of event is ledgered and writes nothing", async () => {
  const r = await send(event({ type: "TaskCreate", id: "t1" }));
  assert.equal(r.status, 200);
  assert.equal(contacts().length + opps().length, 0);
});

await test("the health answer names the preferred header", async () => {
  assert.equal((await (await GET()).json()).preferredHeader, "X-GHL-Signature");
});

await pg.close();
console.log(`\n${pass} passed, ${failed} failed`);
process.exit(failed ? 1 : 0);
