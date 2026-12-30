// What the pages and the scheduled job share: the Follow Up Boss client, the D1 store, sign-in and unsubscribe.
import plan from "./plan.json" with { type: "json" };

const API = "https://api.followupboss.com/v1";
export const SYSTEM = "open-house-signin";
export const SOURCE = "Open house QR";
export const VOICEMAIL_SOURCE = "Open house QR (voicemail only)";
export const QUIET_SOURCE = "Open house QR (no follow up)";
export const OPTED_OUT = "Unsubscribed";
export const HAS_AGENT = "Has an agent";
export const NOT_STARTED = "Follow up not started";
export const PEOPLE_FIELDS = "id,tags,stage,customConsentBasis,customConsentDate";
// Days that implied consent lasts under Canada's anti spam law.
export const CONSENT_DAYS = { "implied inquiry": 183, "implied business": 730 };

export const day = (date) => date.toISOString().slice(0, 10);
export const fill = (text) => String(text).replace(/\{(business|brokerage|phone)\}/g, (_, key) => plan.sender[key]);
export const consentEnds = (basis, date) => new Date(date).getTime() + CONSENT_DAYS[basis] * 86_400_000;

// Every try is counted, because a free Worker may only make 50 outside requests each time it runs.
export function client(env) {
  const api = { used: 0 };
  api.call = async (method, path, params, body) => {
    const url = (env.FUB_BASE_URL || API) + path + (params ? "?" + new URLSearchParams(params) : "");
    const system = env.FUB_SYSTEM || SYSTEM;
    const headers = {
      Authorization: "Basic " + btoa(env.FUB_API_KEY + ":"),
      Accept: "application/json",
      "Content-Type": "application/json",
      "X-System": system,
    };
    if (env.FUB_SYSTEM_KEY) headers["X-System-Key"] = env.FUB_SYSTEM_KEY;
    for (let attempt = 0; ; attempt++) {
      api.used++;
      const response = await fetch(url, { method, headers, body: body && JSON.stringify(body) });
      if (response.status === 429 && attempt < 2) {
        const wait = Math.min(Number(response.headers.get("Retry-After") || 5), 10);
        await new Promise((done) => setTimeout(done, wait * 1000));
        continue;
      }
      if (!response.ok) {
        const error = new Error(`${method} ${path} answered ${response.status}`);
        error.status = response.status;
        throw error;
      }
      const text = await response.text();
      return { status: response.status, body: text ? JSON.parse(text) : {} };
    }
  };
  api.every = async (path, key, params = {}) => {
    const rows = [];
    let next;
    do {
      const { body } = await api.call("GET", path, { ...params, limit: 100, ...(next && { next }) });
      const page = body[key] || [];
      rows.push(...page);
      next = page.length ? body._metadata?.next : null;
    } while (next);
    return rows;
  };
  api.people = async (search) => {
    const { body } = await api.call("GET", "/people", {
      ...search, includeTrash: "true", limit: 100, fields: PEOPLE_FIELDS,
    });
    return body.people || [];
  };
  return api;
}

const TABLES = [
  "CREATE TABLE IF NOT EXISTS queue (id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, at TEXT NOT NULL, data TEXT NOT NULL, tries INTEGER NOT NULL DEFAULT 0, tasked INTEGER NOT NULL DEFAULT 0)",
  "CREATE TABLE IF NOT EXISTS unsubscribed (contact TEXT PRIMARY KEY, at TEXT NOT NULL)",
  "CREATE TABLE IF NOT EXISTS counts (name TEXT PRIMARY KEY, n INTEGER NOT NULL)",
  "CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
  "CREATE TABLE IF NOT EXISTS done (id INTEGER PRIMARY KEY)",
];
const ready = new WeakSet();

export async function store(env) {
  if (!ready.has(env.DB)) {
    await env.DB.batch(TABLES.map((sql) => env.DB.prepare(sql)));
    ready.add(env.DB);
  }
  return env.DB;
}

export async function bump(env, name, by = 1) {
  const db = await store(env);
  const row = await db.prepare(
    "INSERT INTO counts (name, n) VALUES (?1, ?2) ON CONFLICT(name) DO UPDATE SET n = n + ?2 RETURNING n",
  ).bind(name, by).first();
  return row.n;
}

export async function getMeta(env, key) {
  const row = await (await store(env)).prepare("SELECT value FROM meta WHERE key = ?1").bind(key).first();
  return row?.value ?? null;
}

export async function setMeta(env, key, value) {
  await (await store(env)).prepare(
    "INSERT INTO meta (key, value) VALUES (?1, ?2) ON CONFLICT(key) DO UPDATE SET value = ?2",
  ).bind(key, String(value)).run();
}

export async function enqueue(env, kind, data, at) {
  await (await store(env)).prepare("INSERT INTO queue (kind, at, data) VALUES (?1, ?2, ?3)")
    .bind(kind, at.toISOString(), JSON.stringify(data)).run();
}

// An address is kept only as its hash: enough to stop a sign-in that was still waiting when they unsubscribed.
async function hashed(contact) {
  const bytes = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(contact));
  return [...new Uint8Array(bytes)].map((byte) => byte.toString(16).padStart(2, "0")).join("");
}

// When they unsubscribed after the moment given, or nothing. A store that is down does not stop a sign-in.
async function unsubscribedSince(env, contacts, at) {
  try {
    const db = await store(env);
    for (const contact of contacts.filter(Boolean)) {
      const row = await db.prepare("SELECT at FROM unsubscribed WHERE contact = ?1").bind(await hashed(contact)).first();
      if (row && row.at > at.toISOString()) return row.at;
    }
  } catch (error) {
    console.error(`unsubscribes not read: ${error.message}`);
  }
  return "";
}

async function rememberUnsubscribe(env, contact, at) {
  await (await store(env)).prepare(
    "INSERT INTO unsubscribed (contact, at) VALUES (?1, ?2) ON CONFLICT(contact) DO UPDATE SET at = ?2",
  ).bind(await hashed(contact), at.toISOString()).run();
}

export async function pausePlans(api, personId, keep = () => false) {
  const rows = await api.every("/actionPlansPeople", "actionPlansPeople", { personId });
  for (const row of rows.filter((r) => r.status === "Running" && !keep(r))) {
    await api.call("PUT", `/actionPlansPeople/${row.id}`, null, { status: "Paused" });
  }
}

// A visit is what the visitor typed and ticked. progress.sent keeps a retry from writing the visit twice.
export async function signIn(api, env, visit, listing, at, progress = {}) {
  const { email, phone } = visit;
  const known = await api.people({ email });
  const tagged = (tag) => known.some((person) => person.tags?.includes(tag));
  // Set when a sign-in that was still waiting is saved after they had unsubscribed.
  const since = await unsubscribedSince(env, [email, phone], at);
  const optedOut = tagged(OPTED_OUT) || Boolean(since);
  const asked = visit.follow || visit.voicemail;
  const start = asked && !optedOut && !visit.agent;

  const person = {
    firstName: visit.first, lastName: visit.last, emails: [{ value: email }],
    tags: ["Open house", listing.id, ...(visit.agent ? [HAS_AGENT] : [])],
    customListingVideo: listing.id,
  };
  if (phone) person.phones = [{ value: phone }];
  if (start) {
    const before = known.map((p) => String(p.customConsentBasis || "")).join(" ");
    const channels = [
      (visit.follow || before.includes("email, text")) && "email, text",
      (visit.voicemail || before.includes("voicemail")) && "voicemail",
    ].filter(Boolean);
    person.customConsentBasis = "express: " + channels.join(", ");
    person.customConsentDate = day(at);
  } else if (!known.length) {
    person.customConsentBasis = "none";
  }

  let id;
  if (!progress.sent) {
    const ticked = `Consent form ${plan.consent_wording.version}, ${at.toISOString()}: email and text ${visit.follow ? "yes" : "no"}, voicemail ${visit.voicemail ? "yes" : "no"}, has an agent ${visit.agent ? "yes" : "no"}.`;
    const note = optedOut && asked ? " They had unsubscribed, so nothing was restarted: ask them first." : "";
    const source = !start ? QUIET_SOURCE : visit.follow ? SOURCE : VOICEMAIL_SOURCE;
    const sent = await api.call("POST", "/events", null, {
      source, system: env.FUB_SYSTEM || SYSTEM, type: "Visited Open House", person,
      property: listing.property, message: `Signed in at ${listing.property.street}. ${ticked}${note}`,
    });
    // 204 means the account has archived this lead source, so nothing was created.
    if (sent.status === 204) return { outcome: "ignored" };
    progress.sent = true;
    id = sent.body.id;
  }
  // The unsubscribe found nobody at the time, so it is applied now that the person exists.
  if (since) await unsubscribe(api, env, email, new Date(since));

  if (visit.agent) {
    for (const each of await api.people({ email })) await pausePlans(api, each.id);
    return { outcome: "has an agent" };
  }
  if (!start) return { outcome: optedOut ? "opted out earlier" : "saved, no follow up asked" };

  // They ticked again and no longer say they have an agent, so the old mark comes off.
  for (const each of known.filter((p) => p.tags?.includes(HAS_AGENT))) {
    const [now] = await api.people({ id: each.id });
    await api.call("PUT", `/people/${each.id}`, null, { tags: now.tags.filter((tag) => tag !== HAS_AGENT) });
  }
  if (!id) id = (await api.people({ email }))[0]?.id;
  if (!id) throw new Error("the event was taken but no person has this email");
  const plans = new Map((await api.every("/actionPlans", "actionPlans")).map((row) => [row.name, row.id]));
  let missing = 0;
  for (const seq of plan.sequences) {
    if (seq.starts.by !== "signin") continue;
    if (!(seq.consent === "express_voicemail" ? visit.voicemail : visit.follow)) continue;
    const planId = plans.get(seq.plan) ?? (env.STAND_IN === "1" ? plans.get(seq.stand_in) : undefined);
    if (!planId) {
      missing++;
      console.error(`action plan not built: ${seq.plan}`);
      continue;
    }
    const rows = await api.every("/actionPlansPeople", "actionPlansPeople", { personId: id });
    if (!rows.some((row) => row.actionPlanId === planId)) {
      await api.call("POST", "/actionPlansPeople", null, { personId: id, actionPlanId: planId });
    }
  }
  // Said on the person, where the agent will see it, because a log line reaches nobody.
  if (missing) await api.call("PUT", `/people/${id}`, { mergeTags: "true" }, { tags: [NOT_STARTED] });
  return { outcome: missing ? "plan not built" : "plans started" };
}

export async function unsubscribe(api, env, contact, at) {
  // Kept apart from the calls below, so that a store that is down does not stop the unsubscribe itself.
  try {
    await rememberUnsubscribe(env, contact, at);
  } catch (error) {
    console.error(`unsubscribe not remembered: ${error.message}`);
  }
  const found = await api.people(contact.includes("@") ? { email: contact } : { phone: contact });
  for (const person of found) {
    await api.call("PUT", `/people/${person.id}`, { mergeTags: "true" }, {
      tags: [OPTED_OUT], customConsentBasis: "withdrawn", customConsentDate: day(at),
    });
    await pausePlans(api, person.id);
  }
  return { outcome: `${found.length} unsubscribed` };
}
