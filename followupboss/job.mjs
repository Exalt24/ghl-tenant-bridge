// The scheduled job: retry what failed, record implied consent, pause what may no longer be sent, report weekly.
import plan from "./plan.json" with { type: "json" };
import {
  CONSENT_DAYS, HAS_AGENT, NOT_STARTED, OPTED_OUT, PEOPLE_FIELDS, bump, client, consentEnds, day, getMeta,
  pausePlans, setMeta, signIn, store, unsubscribe,
} from "./lib.mjs";

// A free Worker stops at 50 outside requests in one run. Work left over waits for the next run.
const LIMIT = 45;
const REPORT_TAG = "Kit report";
const INQUIRIES = "Registration,Inquiry,Property Inquiry,General Inquiry,Seller Inquiry";
const TRIES_BEFORE_TASK = 3;
const DAY = 86_400_000;

const room = (api, need = 1) => api.used + need <= LIMIT;
// The account said no to this one record, which trying again will not change.
const refused = (error) => error.status >= 400 && error.status < 500 && error.status !== 429;
const basisOf = (person) => String(person.customConsentBasis || "");
const tagged = (person, tag) => Boolean(person.tags?.includes(tag));

// Whether a new implied basis lasts longer than what is on file. A yes and a no are never overwritten.
function lasts(person, basis, date) {
  const current = basisOf(person);
  if (tagged(person, OPTED_OUT) || current === "withdrawn" || current.startsWith("express")) return false;
  if (!(current in CONSENT_DAYS) || !person.customConsentDate) return true;
  return consentEnds(basis, date) > consentEnds(current, person.customConsentDate);
}

async function record(api, env, person, basis, date) {
  await api.call("PUT", `/people/${person.id}`, null, { customConsentBasis: basis, customConsentDate: date });
  person.customConsentBasis = basis;
  person.customConsentDate = date;
  await bump(env, "recorded");
}

async function peopleById(api, ids) {
  const found = new Map();
  for (let start = 0; start < ids.length; start += 100) {
    const rows = await api.people({ id: ids.slice(start, start + 100).join(",") });
    for (const person of rows) found.set(person.id, person);
  }
  return found;
}

// Tasks need a person to hang on, so the reports get one made for them.
async function reportPerson(api, env) {
  const kept = await getMeta(env, "report_person");
  if (kept) return Number(kept);
  let [person] = await api.people({ tags: REPORT_TAG });
  if (!person) {
    const made = await api.call("POST", "/people", null, {
      firstName: "Open house kit", lastName: "Reports", tags: [REPORT_TAG],
    });
    person = made.body;
  }
  await setMeta(env, "report_person", person.id);
  return person.id;
}

async function addTask(api, env, name, now, personId) {
  let userId = Number(env.REPORT_USER_ID || 0);
  if (!userId) {
    const { body } = await api.call("GET", "/users", { limit: 100 });
    userId = (body.users.find((user) => user.isOwner) || body.users[0]).id;
  }
  const target = personId || await reportPerson(api, env);
  try {
    await api.call("POST", "/tasks", null, {
      personId: target, assignedUserId: userId, name: name.slice(0, 250), type: "Follow Up", dueDate: day(now),
    });
  } catch (error) {
    // The kept report person may have been deleted, so the next run looks for one again.
    if (!personId) await (await store(env)).prepare("DELETE FROM meta WHERE key = 'report_person'").run();
    throw error;
  }
}

async function report(api, env, now) {
  const last = await getMeta(env, "last_report");
  if (last && now - new Date(last) < 7 * DAY) return false;
  const db = await store(env);
  const counts = (await db.prepare("SELECT name, n FROM counts WHERE name NOT LIKE 'cap:%'").all()).results;
  const got = Object.fromEntries(counts.map((row) => [row.name, row.n]));
  const waiting = (await db.prepare("SELECT COUNT(*) AS n FROM queue").first()).n;
  const { body } = await api.call("GET", "/people", { tags: NOT_STARTED, limit: 1, fields: "id" });
  await addTask(api, env, `Open house kit, week to ${day(now)}: ${got.failed ? `FAILED STEPS: ${got.failed} (see the Worker log), ` : ""}${got.signins || 0} sign-ins, ${got.unsubscribes || 0} unsubscribes, ${got.paused || 0} plans paused, ${got.recorded || 0} consent records, ${waiting} waiting to be saved, ${body._metadata.total} with no plan started.`, now);
  await db.batch([
    ...counts.map((row) => db.prepare("UPDATE counts SET n = n - ?2 WHERE name = ?1").bind(row.name, row.n)),
    db.prepare("DELETE FROM counts WHERE name LIKE 'cap:%' AND name < ?1").bind(`cap:${day(now)}`),
  ]);
  await setMeta(env, "last_report", now.toISOString());
  return true;
}

async function retry(api, env, now) {
  const db = await store(env);
  const rows = (await db.prepare("SELECT * FROM queue ORDER BY tries, id LIMIT 20").all()).results;
  let saved = 0;
  for (const row of rows) {
    if (api.used > LIMIT / 2) break;
    const data = JSON.parse(row.data);
    try {
      if (row.kind === "signin") {
        const listing = plan.listings.find((item) => item.id === data.listing);
        if (!listing) throw new Error(`no listing ${data.listing}`);
        await signIn(api, env, data.visit, listing, new Date(row.at), data);
      } else {
        await unsubscribe(api, env, data.contact, new Date(row.at));
      }
      await db.prepare("DELETE FROM queue WHERE id = ?1").bind(row.id).run();
      saved++;
    } catch (error) {
      console.error(`retry of ${row.kind} ${row.id} failed: ${error.message}`);
      await db.prepare("UPDATE queue SET tries = tries + 1, data = ?2 WHERE id = ?1")
        .bind(row.id, JSON.stringify(data)).run();
      if (!row.tasked && row.tries + 1 >= TRIES_BEFORE_TASK && room(api, 4)) {
        const what = row.kind === "signin"
          ? `Add by hand, open house sign-in not saved: ${data.visit.first} ${data.visit.last} ${data.visit.email} ${data.visit.phone}`
          : `Unsubscribe by hand: ${data.contact}`;
        try {
          await addTask(api, env, what, now);
          await db.prepare("UPDATE queue SET tasked = 1 WHERE id = ?1").bind(row.id).run();
        } catch (failed) {
          console.error(`no task for ${row.kind} ${row.id}: ${failed.message}`);
        }
      }
      // The task now holds it, so the copy here goes. An unsubscribe is kept until it works.
      if (row.kind === "signin" && row.tasked && now - new Date(row.at) > 30 * DAY) {
        await db.prepare("DELETE FROM queue WHERE id = ?1").bind(row.id).run();
      }
    }
  }
  return saved;
}

// New inquiries start or restart the six month clock, for contacts already there as much as for new ones.
async function recordInquiries(api, env) {
  if (!room(api, 3)) return;
  const after = Number(await getMeta(env, "events_after") || 0);
  const { body } = await api.call("GET", "/events", { type: INQUIRIES, sort: "id", idGreaterThan: after, limit: 100 });
  const events = body.events || [];
  if (!events.length) return;
  const newest = new Map();
  for (const event of events) {
    const date = String(event.created).slice(0, 10);
    if (date > (newest.get(event.personId) || "")) newest.set(event.personId, date);
  }
  const people = await peopleById(api, [...newest.keys()]);
  let reached = after;
  for (const event of events) {
    const person = people.get(event.personId);
    if (person && lasts(person, "implied inquiry", newest.get(event.personId))) {
      // Stopping here leaves room for the pauses below.
      if (api.used > LIMIT / 2 + 5) break;
      try {
        await record(api, env, person, "implied inquiry", newest.get(event.personId));
      } catch (error) {
        // A refused record is left behind, so that it cannot hold back everyone after it.
        if (!refused(error)) throw error;
        console.error(`consent not recorded for person ${person.id}: ${error.message}`);
      }
    }
    reached = event.id;
  }
  await setMeta(env, "events_after", reached);
}

function expired(person, now) {
  const basis = basisOf(person);
  return basis in CONSENT_DAYS && Boolean(person.customConsentDate)
    && consentEnds(basis, person.customConsentDate) < now.getTime();
}

// Why this person may not be followed up, or nothing.
async function refusal(api, env, person, now) {
  if (tagged(person, OPTED_OUT) || basisOf(person) === "withdrawn") return "unsubscribed";
  if (tagged(person, HAS_AGENT)) return "has an agent";
  if (!expired(person, now)) return "";
  // A newer inquiry that has not been recorded yet would make this pause wrong, so it is looked for first.
  const { body } = await api.call("GET", "/events", { personId: person.id, type: INQUIRIES, limit: 1 });
  const date = String(body.events?.[0]?.created || "").slice(0, 10);
  if (date && lasts(person, "implied inquiry", date)) await record(api, env, person, "implied inquiry", date);
  return expired(person, now) ? "consent ran out" : "";
}

// Becoming a past client or a listing client: the lead plans that were running before it stop.
async function moveOn(api, env, rows, people, plans) {
  const idOf = (seq) => plans.get(seq.plan) ?? (env.STAND_IN === "1" ? plans.get(seq.stand_in) : undefined);
  const db = await store(env);
  // Client plans this run had no room for. The sweep leaves them alone until they have been looked at.
  const waiting = new Set();
  for (const seq of plan.sequences.filter((each) => each.starts.by === "automation")) {
    for (const row of rows.filter((each) => each.actionPlanId === idOf(seq))) {
      const person = people.get(row.personId);
      if (!person || person.stage !== seq.starts.stage) continue;
      const started = String(row.created).slice(0, 10);
      try {
        if (await db.prepare("SELECT id FROM done WHERE id = ?1").bind(row.id).first()) continue;
        if (!room(api, 6)) {
          waiting.add(row.id);
          continue;
        }
        // Deals take months, so an inquiry or a purchase within the two years a purchase counts for makes this client
        // business done from that day. So does a client with nothing on file ("none" is a no and stays), and a new
        // listing however old the last purchase is. An older date is more likely an old contact being tidied up.
        const basis = basisOf(person);
        const recent = Boolean(person.customConsentDate)
          && consentEnds("implied business", person.customConsentDate) >= new Date(started).getTime();
        if ((!basis
            || (basis === "implied inquiry" && recent)
            || (basis === "implied business" && (seq.starts.stage === "Active Listing" || recent)))
            && lasts(person, "implied business", started)) {
          await record(api, env, person, "implied business", started);
        }
        // They are this agent's client now, so an open house answer about another agent no longer counts.
        if (tagged(person, HAS_AGENT)) {
          const tags = person.tags.filter((tag) => tag !== HAS_AGENT);
          await api.call("PUT", `/people/${person.id}`, null, { tags });
          person.tags = tags;
        }
        const older = new Set(plan.sequences.filter((each) => each !== seq).map(idOf).filter(Boolean));
        await pausePlans(api, person.id, (other) => !older.has(other.actionPlanId) || other.id > row.id);
        await db.prepare("INSERT INTO done (id) VALUES (?1)").bind(row.id).run();
      } catch (error) {
        console.error(`older plans of person ${person.id} not paused: ${error.message}`);
      }
    }
  }
  return waiting;
}

// The newest page every run, and one further page of the rest, so the whole account is gone round in turn.
async function sweep(api, env, now) {
  if (!room(api, 8)) return 0;
  const list = async (next) => (await api.call("GET", "/actionPlansPeople", { limit: 100, ...(next && { next }) })).body;
  const plans = new Map((await api.every("/actionPlans", "actionPlans")).map((row) => [row.name, row.id]));
  const first = await list();
  const saved = await getMeta(env, "sweep_next");
  let further = null;
  if (saved) {
    try {
      further = await list(saved);
    } catch (error) {
      console.error(`sweep starts over: ${error.message}`);
    }
  }
  const rows = [...new Map([...first.actionPlansPeople, ...(further?.actionPlansPeople || [])]
    .map((row) => [row.id, row])).values()];
  const people = await peopleById(api, [...new Set(rows.map((row) => row.personId))]);
  const waiting = await moveOn(api, env, rows, people, plans);

  let paused = 0;
  const why = new Map();
  let finished = !waiting.size;
  for (const row of rows.filter((each) => each.status === "Running" && !waiting.has(each.id))) {
    const person = people.get(row.personId);
    if (!person) continue;
    if (!room(api, 3)) {
      finished = false;
      break;
    }
    // One record that fails is met again on the next round; the others are not held back by it.
    try {
      if (!why.has(person.id)) why.set(person.id, await refusal(api, env, person, now));
      if (!why.get(person.id)) continue;
      await api.call("PUT", `/actionPlansPeople/${row.id}`, null, { status: "Paused" });
      console.log(`paused plan ${row.actionPlanId} for person ${person.id}: ${why.get(person.id)}`);
      await bump(env, "paused");
      paused++;
    } catch (error) {
      console.error(`plan ${row.id} not paused: ${error.message}`);
    }
  }
  if (finished) await setMeta(env, "sweep_next", (saved ? further : first)?._metadata?.next || "");
  return paused;
}

export async function run(env, now = new Date()) {
  const api = client(env);
  const done = { at: now.toISOString() };
  const steps = [["reported", report], ["saved", retry]];
  // While the pages take only made-up contacts, what was already in the account is left alone.
  if (env.DEMO !== "1") steps.push(["inquiries", recordInquiries], ["paused", sweep]);
  // One failing step does not keep the others from running.
  for (const [name, step] of steps) {
    try {
      done[name] = await step(api, env, now);
    } catch (error) {
      done[name] = `failed: ${error.message}`;
      console.error(`${name} failed: ${error.message}`);
      // The weekly task says so, or a broken step would read as a quiet week.
      await bump(env, "failed").catch((also) => console.error(`failure not counted: ${also.message}`));
    }
  }
  done.requests = api.used;
  await setMeta(env, "last_run", JSON.stringify(done));
  console.log(`scheduled: ${JSON.stringify(done)}`);
  return done;
}
