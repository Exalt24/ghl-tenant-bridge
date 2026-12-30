// The open house sign-in and unsubscribe pages as a Cloudflare Worker in front of the Follow Up Boss API.
// A follow up starts only for a ticked box, and what cannot be saved is kept and tried again by the scheduled job.
import plan from "./plan.json" with { type: "json" };
import { run } from "./job.mjs";
import { bump, client, day, enqueue, fill, signIn, unsubscribe } from "./lib.mjs";

const MAX_BODY = 10_000;
const WEB_ADDRESS = /(https?:|www\.|\.(com|net|org|info|biz|ru|io|ca)\b)/i;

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
h1{font-size:1.4rem;margin:.2rem 0 1rem}h2{font-size:1.05rem}label{display:block;margin:.7rem 0}
input[type=text],input[type=email],input[type=tel]{display:block;box-sizing:border-box;width:100%;padding:.6rem;font:inherit;border:1px solid #8a94a3;border-radius:6px}
.tick{display:flex;gap:.6rem;align-items:flex-start}.tick input{width:1.3rem;height:1.3rem;flex:none}
button{width:100%;padding:.75rem;font:inherit;font-weight:600;color:#fff;background:#14532d;border:0;border-radius:6px;margin-top:.6rem}
.demo{background:#fef3c7;border-radius:6px;padding:.6rem .8rem;font-size:.9rem}
.error{background:#fee2e2;border-radius:6px;padding:.6rem .8rem}
.notice{font-size:.85rem;color:#4b5563}
footer{margin-top:1.5rem;border-top:1px solid #d5dae1;padding-top:.7rem;font-size:.85rem;color:#4b5563}
.hp{position:absolute;left:-10000px}
</style></head><body>${demo}<h1>${escape(title)}</h1>${inner}
<footer>${escape(sender.business)}, ${escape(sender.brokerage)}, ${escape(sender.mailing_address)}<br>${escape(sender.email)}, ${escape(sender.phone)}<br>
<a href="/unsubscribe">Unsubscribe</a> &middot; <a href="/privacy">Privacy</a></footer></body></html>`,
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

const problem = (error) => (error ? `<p class=error role=alert>${escape(error)}</p>` : "");

// Shown again with what was typed, so a mistake costs one correction and not the whole form.
function signInForm(env, listing, typed = new URLSearchParams(), error = "", status = 200) {
  const input = (label, type, name, extra) =>
    `<label>${label} <input type=${type} name=${name} value="${escape(typed.get(name) || "")}" ${extra}></label>`;
  const tick = (name, words) =>
    `<label class=tick><input type=checkbox name=${name} value=yes${typed.get(name) === "yes" ? " checked" : ""}> <span>${escape(words)}</span></label>`;
  const sender = plan.sender;
  return page(env, listing.property.street, `${problem(error)}<p>Welcome. Please sign in.</p>
<form method=post>
${input("First name", "text", "first_name", "required maxlength=60 autocomplete=given-name")}
${input("Last name", "text", "last_name", "maxlength=60 autocomplete=family-name")}
${input("Email", "email", "email", "required maxlength=120 autocomplete=email")}
${input("Phone", "tel", "phone", "maxlength=30 autocomplete=tel")}
${tick("has_agent", "I am already working with another real estate agent.")}
${tick("consent", fill(plan.consent_wording.follow_up))}
${tick("voicemail", fill(plan.consent_wording.voicemail))}
<div class=hp aria-hidden=true><label>Leave this empty <input type=text name=leave_blank tabindex=-1 autocomplete=off></label></div>
<button>Sign in</button></form>
<p class=notice>${escape(sender.business)} with ${escape(sender.brokerage)} collects these details to record your visit and, if you tick a box, to follow up. They are kept with our service providers, which may store them in the United States. <a href="/privacy">How we handle them</a>.</p>`, status);
}

const unsubscribeForm = (env, typed = new URLSearchParams(), error = "", status = 200) =>
  page(env, "Unsubscribe", `${problem(error)}<p>Enter the email or phone number we have been using.</p>
<form method=post><label>Email or phone <input type=text name=contact required maxlength=120 value="${escape(typed.get("contact") || "")}"></label>
<button>Unsubscribe</button></form>`, status);

function privacyPage(env) {
  const sender = plan.sender;
  const who = escape(`${sender.business}, ${sender.brokerage}`);
  return page(env, "Privacy", `<h2>Who collects it</h2><p>${who}</p>
<h2>What and why</h2><p>Your name, email, phone number, the home you visited, the boxes you ticked and when. We use them to record the visit and, only if you asked, to email, text or call you about homes.</p>
<h2>Where it is kept</h2><p>In Follow Up Boss, our contact system run by a United States company, and in Cloudflare, which serves this page and holds a sign-in briefly when it cannot be saved at once. Your details may be stored and handled outside Canada, including in the United States, where that country's laws apply.</p>
<h2>How long</h2><p>${escape(plan.privacy.retention)}</p>
<h2>Your choices</h2><p><a href="/unsubscribe">Unsubscribe</a> at any time. To see, correct or delete what we hold, write to ${escape(sender.email)}. You may also complain to the Office of the Privacy Commissioner of Canada.</p>`);
}

// A public page connected to a test account must not take a real person's address.
const demoEmail = (email) => email.endsWith("@example.com");
const demoPhone = (digits) => /^\d{3}55501\d\d$/.test(digits);
const tenDigits = (raw) => {
  const digits = raw.replace(/\D/g, "");
  return digits.length === 11 && digits.startsWith("1") ? digits.slice(1) : digits;
};

function readSignIn(env, form) {
  const email = (form.get("email") || "").trim().toLowerCase();
  const first = (form.get("first_name") || "").trim().slice(0, 60);
  const last = (form.get("last_name") || "").trim().slice(0, 60);
  const rawPhone = (form.get("phone") || "").trim();
  const phone = tenDigits(rawPhone);
  if (!first || !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email) || email.length > 120) {
    return { error: "Please give a first name and an email." };
  }
  if (WEB_ADDRESS.test(first) || WEB_ADDRESS.test(last)) return { error: "Please give your name without a web address." };
  if (rawPhone && phone.length !== 10) return { error: "Please give a ten digit phone number, or leave it empty." };
  if (env.DEMO === "1" && (!demoEmail(email) || (phone && !demoPhone(phone)))) {
    return { error: "This demonstration only takes an example.com email and a 555-01 phone number." };
  }
  return {
    email, first, last, phone,
    follow: form.get("consent") === "yes",
    voicemail: form.get("voicemail") === "yes" && Boolean(phone),
    agent: form.get("has_agent") === "yes",
  };
}

function readUnsubscribe(env, form) {
  const contact = (form.get("contact") || "").trim().toLowerCase().slice(0, 120);
  const byEmail = contact.includes("@");
  const value = byEmail ? contact : tenDigits(contact);
  if (byEmail ? !/^[^\s@]+@[^\s@]+$/.test(value) : value.length !== 10) {
    return { error: "Please give an email or a ten digit phone number." };
  }
  if (env.DEMO === "1" && !(byEmail ? demoEmail(value) : demoPhone(value))) {
    return { error: "This demonstration only takes an example.com email or a 555-01 phone number." };
  }
  return { contact: value };
}

// A listing may name the hours its code works, so a photo of it is no use afterwards.
function closed(listing, now) {
  const open = listing.open;
  return Boolean(open) && (now < new Date(open.from) || now > new Date(open.to));
}

// The count is a courtesy limit, so a store that is down lets the visitor through.
async function overCap(env, now) {
  try {
    return await bump(env, `cap:${day(now)}`) > plan.daily_cap;
  } catch (error) {
    console.error(`cap not counted: ${error.message}`);
    return false;
  }
}

async function count(env, name) {
  try {
    await bump(env, name);
  } catch (error) {
    console.error(`${name} not counted: ${error.message}`);
  }
}

async function handle(request, env) {
  const url = new URL(request.url);
  const path = url.pathname;
  if (path === "/privacy") return privacyPage(env);
  if (path === "/video") {
    const home = plan.listings.find((item) => item.id === url.searchParams.get("home"));
    if (home?.video) return new Response(null, { status: 302, headers: { Location: home.video } });
    return page(env, "No video yet", "<p>Reply to the email and we will send it to you.</p>", 404);
  }
  const signin = path === "/signin";
  if (!signin && path !== "/unsubscribe") return page(env, "Not found", "", 404);
  const listing = signin && plan.listings.find((item) => item.id === url.searchParams.get("listing"));
  if (signin && !listing) return page(env, "Unknown listing", "<p>Ask the agent for the right code.</p>", 404);
  const now = new Date();
  if (signin && closed(listing, now)) {
    return page(env, "Sign-in is closed", "<p>This open house is not on right now. Please speak with the agent.</p>", 403);
  }
  if (request.method === "GET") return signin ? signInForm(env, listing) : unsubscribeForm(env);
  if (request.method !== "POST") return page(env, "Not allowed", "", 405);

  const text = await request.text();
  if (!text || text.length > MAX_BODY) {
    return page(env, "That did not work", `<p>Bad form.</p><p><a href="${escape(path + url.search)}">Back to the form</a></p>`, 400);
  }
  const form = new URLSearchParams(text);
  const again = (error, status) => signin
    ? signInForm(env, listing, form, error, status)
    : unsubscribeForm(env, form, error, status);
  if (env.LIMITER) {
    const who = request.headers.get("CF-Connecting-IP") || "unknown";
    const { success } = await env.LIMITER.limit({ key: who + path });
    if (!success) return again("Too many tries. Please wait a minute.", 429);
  }
  const done = signin
    ? page(env, "Thanks, you are signed in", "<p>Enjoy the visit.</p>")
    : page(env, "Done", "<p>If that address or number is on our list, it gets no more follow ups.</p>");
  // A field people cannot see: only a form filling robot writes in it. Logged, in case a browser filled it in.
  if (signin && form.get("leave_blank")) {
    console.log(`${path}: hidden field was filled, nothing saved`);
    return done;
  }
  const read = signin ? readSignIn(env, form) : readUnsubscribe(env, form);
  if (read.error) return again(read.error, 400);
  if (signin && await overCap(env, now)) return again("Too many sign-ins today. Please tell the agent.", 429);

  const progress = {};
  try {
    const api = client(env);
    const result = signin
      ? await signIn(api, env, read, listing, now, progress)
      : await unsubscribe(api, env, read.contact, now);
    console.log(`${path}: ${result.outcome}`);
  } catch (error) {
    console.error(`${path} failed: ${error.message}`);
    try {
      const data = signin ? { visit: read, listing: listing.id, ...progress } : read;
      await enqueue(env, signin ? "signin" : "unsubscribe", data, now);
    } catch (lost) {
      console.error(`${path} not kept either: ${lost.message}`);
      return again("That did not save. Please tell the agent.", 502);
    }
  }
  await count(env, signin ? "signins" : "unsubscribes");
  return done;
}

export default {
  fetch: handle,
  async scheduled(controller, env) {
    await run(env, new Date(controller.scheduledTime || Date.now()));
  },
};
