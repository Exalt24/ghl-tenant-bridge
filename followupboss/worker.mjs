// The open house sign-in and unsubscribe pages as a Cloudflare Worker in front of the Follow Up Boss API.
// A follow up starts only for a ticked box, and an unsubscribe tags the person and pauses their plans.
import plan from "./plan.json" with { type: "json" };

const API = "https://api.followupboss.com/v1";
const SYSTEM = "open-house-signin";
export const SOURCE = "Open house QR";
export const QUIET_SOURCE = "Open house QR (no follow up)";
export const OPTED_OUT = "Unsubscribed";
export const NOT_STARTED = "Follow up not started";
const MAX_BODY = 10_000;

async function fub(env, method, path, params, body) {
  const url = (env.FUB_BASE_URL || API) + path + (params ? "?" + new URLSearchParams(params) : "");
  const headers = {
    Authorization: "Basic " + btoa(env.FUB_API_KEY + ":"),
    Accept: "application/json",
    "Content-Type": "application/json",
    "X-System": SYSTEM,
  };
  if (env.FUB_SYSTEM_KEY) headers["X-System-Key"] = env.FUB_SYSTEM_KEY;
  for (let attempt = 0; ; attempt++) {
    const response = await fetch(url, { method, headers, body: body && JSON.stringify(body) });
    if (response.status === 429 && attempt < 2) {
      const wait = Math.min(Number(response.headers.get("Retry-After") || 5), 10);
      await new Promise((done) => setTimeout(done, wait * 1000));
      continue;
    }
    if (!response.ok) throw new Error(`${method} ${path} answered ${response.status}`);
    const text = await response.text();
    return { status: response.status, body: text ? JSON.parse(text) : {} };
  }
}

async function every(env, path, key, params = {}) {
  const rows = [];
  for (;;) {
    const { body } = await fub(env, "GET", path, { ...params, limit: 100, offset: rows.length });
    const page = body[key] || [];
    rows.push(...page);
    if (!page.length || rows.length >= body._metadata.total) return rows;
  }
}

async function people(env, search) {
  const { body } = await fub(env, "GET", "/people", {
    ...search, includeTrash: "true", limit: 100, fields: "id,tags,customConsentBasis",
  });
  return body.people || [];
}

const escape = (text) => String(text).replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);

function page(env, title, inner, status = 200) {
  const sender = plan.sender;
  const demo = env.DEMO === "1"
    ? "<p class=demo>Demonstration with made-up listings. It only takes example.com emails and 555-01 numbers.</p>"
    : "";
  return new Response(
    `<!doctype html><html lang=en><head><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
<title>${escape(title)}</title><style>
body{font:17px/1.45 system-ui,sans-serif;max-width:26rem;margin:0 auto;padding:1.25rem;color:#1c2430;background:#fff}
h1{font-size:1.4rem;margin:.2rem 0 1rem}label{display:block;margin:.7rem 0}
input[type=text],input[type=email],input[type=tel]{display:block;box-sizing:border-box;width:100%;padding:.6rem;font:inherit;border:1px solid #8a94a3;border-radius:6px}
.tick{display:flex;gap:.6rem;align-items:flex-start}.tick input{width:1.3rem;height:1.3rem;flex:none}
button{width:100%;padding:.75rem;font:inherit;font-weight:600;color:#fff;background:#14532d;border:0;border-radius:6px;margin-top:.6rem}
.demo{background:#fef3c7;border-radius:6px;padding:.6rem .8rem;font-size:.9rem}
footer{margin-top:1.5rem;border-top:1px solid #d5dae1;padding-top:.7rem;font-size:.85rem;color:#4b5563}
.hp{position:absolute;left:-10000px}
</style></head><body>${demo}<h1>${escape(title)}</h1>${inner}
<footer>${escape(sender.business)}, ${escape(sender.mailing_address)}<br>${escape(sender.email)}, ${escape(sender.phone)}<br>
<a href="/unsubscribe">Unsubscribe</a></footer></body></html>`,
    {
      status,
      headers: {
        "Content-Type": "text/html; charset=utf-8",
        "Cache-Control": "no-store",
        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; base-uri 'none'",
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
      },
    },
  );
}

const signInForm = (env, listing) => page(env, listing.property.street, `<p>Welcome. Please sign in.</p>
<form method=post>
<label>First name <input type=text name=first_name required maxlength=60 autocomplete=given-name></label>
<label>Last name <input type=text name=last_name maxlength=60 autocomplete=family-name></label>
<label>Email <input type=email name=email required maxlength=120 autocomplete=email></label>
<label>Phone <input type=tel name=phone maxlength=30 autocomplete=tel></label>
<label class=tick><input type=checkbox name=consent value=yes> <span>${escape(plan.consent_wording.follow_up)}</span></label>
<label class=tick><input type=checkbox name=voicemail value=yes> <span>${escape(plan.consent_wording.voicemail)}</span></label>
<div class=hp aria-hidden=true><label>Company <input type=text name=company tabindex=-1 autocomplete=off></label></div>
<button>Sign in</button></form>`);

const unsubscribeForm = (env) => page(env, "Unsubscribe", `<p>Enter the email or phone number we have been using.</p>
<form method=post><label>Email or phone <input type=text name=contact required maxlength=120></label>
<button>Unsubscribe</button></form>`);

// A public page connected to a test account must not take a real person's address.
const demoEmail = (email) => email.endsWith("@example.com");
const demoPhone = (digits) => /^\d{3}55501\d\d$/.test(digits);
const tenDigits = (raw) => {
  const digits = raw.replace(/\D/g, "");
  return digits.length === 11 && digits.startsWith("1") ? digits.slice(1) : digits;
};

export async function signIn(env, form, listing, now = new Date()) {
  const email = (form.get("email") || "").trim().toLowerCase();
  const first = (form.get("first_name") || "").trim().slice(0, 60);
  const last = (form.get("last_name") || "").trim().slice(0, 60);
  const rawPhone = (form.get("phone") || "").trim();
  const phone = tenDigits(rawPhone);
  if (!first || !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email) || email.length > 120) {
    return { error: "Please give a first name and an email." };
  }
  if (rawPhone && phone.length !== 10) return { error: "Please give a ten digit phone number, or leave it empty." };
  if (env.DEMO === "1" && (!demoEmail(email) || (phone && !demoPhone(phone)))) {
    return { error: "This demonstration only takes an example.com email and a 555-01 phone number." };
  }
  const follow = form.get("consent") === "yes";
  const voicemail = form.get("voicemail") === "yes" && Boolean(phone);
  const [known] = await people(env, { email });
  const optedOut = Boolean(known?.tags?.includes(OPTED_OUT));
  const start = (follow || voicemail) && !optedOut;

  const person = {
    firstName: first, lastName: last, emails: [{ value: email }],
    tags: ["Open house", listing.id],
  };
  if (phone) person.phones = [{ value: phone }];
  if (start) {
    const before = String(known?.customConsentBasis || "");
    const channels = [
      (follow || before.includes("email, text")) && "email, text",
      (voicemail || before.includes("voicemail")) && "voicemail",
    ].filter(Boolean);
    person.customConsentBasis = "express: " + channels.join(", ");
    person.customConsentDate = now.toISOString().slice(0, 10);
  } else if (!known) {
    person.customConsentBasis = "none";
  }
  const ticked = `Consent form ${plan.consent_wording.version}, ${now.toISOString()}: email and text ${follow ? "yes" : "no"}, voicemail ${voicemail ? "yes" : "no"}.`;
  const note = optedOut && (follow || voicemail) ? " They had unsubscribed, so nothing was restarted: ask them first." : "";
  const sent = await fub(env, "POST", "/events", null, {
    source: start ? SOURCE : QUIET_SOURCE, system: SYSTEM, type: "Visited Open House", person,
    property: listing.property, message: `Signed in at ${listing.property.street}. ${ticked}${note}`,
  });
  // 204 means the account has archived this lead source, so nothing was created.
  if (sent.status === 204) return { outcome: "ignored" };
  if (!start) return { outcome: optedOut ? "opted out earlier" : "saved, no follow up asked" };

  const [saved] = await people(env, { email });
  if (!saved) throw new Error("the event was taken but no person has this email");
  const plans = new Map((await every(env, "/actionPlans", "actionPlans")).map((row) => [row.name, row.id]));
  let missing = 0;
  for (const seq of plan.sequences) {
    if (seq.starts.by !== "signin") continue;
    if (!(seq.consent === "express_voicemail" ? voicemail : follow)) continue;
    const id = plans.get(seq.plan) ?? (env.STAND_IN === "1" ? plans.get(seq.stand_in) : undefined);
    if (!id) {
      missing++;
      console.error(`action plan not built: ${seq.plan}`);
      continue;
    }
    const rows = await every(env, "/actionPlansPeople", "actionPlansPeople", { personId: saved.id });
    if (!rows.some((row) => row.actionPlanId === id)) {
      await fub(env, "POST", "/actionPlansPeople", null, { personId: saved.id, actionPlanId: id });
    }
  }
  // Said on the person, where the agent will see it, because a log line reaches nobody.
  if (missing) await fub(env, "PUT", `/people/${saved.id}`, { mergeTags: "true" }, { tags: [NOT_STARTED] });
  return { outcome: missing ? "plan not built" : "plans started" };
}

export async function unsubscribe(env, form, now = new Date()) {
  const contact = (form.get("contact") || "").trim().toLowerCase().slice(0, 120);
  const byEmail = contact.includes("@");
  const value = byEmail ? contact : tenDigits(contact);
  if (byEmail ? !/^[^\s@]+@[^\s@]+$/.test(value) : value.length !== 10) {
    return { error: "Please give an email or a ten digit phone number." };
  }
  if (env.DEMO === "1" && !(byEmail ? demoEmail(value) : demoPhone(value))) {
    return { error: "This demonstration only takes an example.com email or a 555-01 phone number." };
  }
  const found = await people(env, byEmail ? { email: value } : { phone: value });
  for (const person of found) {
    await fub(env, "PUT", `/people/${person.id}`, { mergeTags: "true" }, {
      tags: [OPTED_OUT], customConsentBasis: "withdrawn", customConsentDate: now.toISOString().slice(0, 10),
    });
    const rows = await every(env, "/actionPlansPeople", "actionPlansPeople", { personId: person.id });
    for (const row of rows.filter((r) => r.status === "Running")) {
      await fub(env, "PUT", `/actionPlansPeople/${row.id}`, null, { status: "Paused" });
    }
  }
  return { outcome: `${found.length} unsubscribed` };
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    const signin = url.pathname === "/signin";
    if (!signin && url.pathname !== "/unsubscribe") return page(env, "Not found", "", 404);
    const listing = signin && plan.listings.find((item) => item.id === url.searchParams.get("listing"));
    if (signin && !listing) return page(env, "Unknown listing", "<p>Ask the agent for the right code.</p>", 404);
    if (request.method === "GET") return signin ? signInForm(env, listing) : unsubscribeForm(env);
    if (request.method !== "POST") return page(env, "Not allowed", "", 405);

    if (env.LIMITER) {
      const who = request.headers.get("CF-Connecting-IP") || "unknown";
      const { success } = await env.LIMITER.limit({ key: who + url.pathname });
      if (!success) return page(env, "One moment", "<p>Too many tries. Please wait a minute.</p>", 429);
    }
    const text = await request.text();
    if (!text || text.length > MAX_BODY) return page(env, "That did not work", "<p>Bad form.</p>", 400);
    const form = new URLSearchParams(text);
    const done = signin
      ? page(env, "Thanks, you are signed in", "<p>Enjoy the visit.</p>")
      : page(env, "Done", "<p>If that address or number is on our list, it gets no more follow ups.</p>");
    // A field people cannot see: only a form filling robot writes in it.
    if (signin && form.get("company")) return done;
    try {
      const result = signin ? await signIn(env, form, listing) : await unsubscribe(env, form);
      if (result.error) return page(env, "Please check", `<p>${escape(result.error)}</p>`, 400);
      console.log(`${url.pathname}: ${result.outcome}`);
    } catch (error) {
      console.error(`${url.pathname} failed: ${error.message}`);
      return page(env, "That did not save", "<p>Please tell the agent.</p>", 502);
    }
    return done;
  },
};
