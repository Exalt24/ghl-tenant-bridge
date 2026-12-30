"""Load a follow up plan into Follow Up Boss through its official API, then prove it worked.

`python fubkit.py check`            is the plan file sound and lawful to send (no account needed)
`python fubkit.py apply --write`    create or update the templates and consent fields
`python fubkit.py test --write`     put made-up leads through every sequence and read them back
`python fubkit.py sheet`            the build sheet for the steps only the account owner can click
`python fubkit.py qr`               one QR code per listing, pointing at the sign-in page
`python fubkit.py retire --write`   move the made-up test leads to the Trash stage

apply, test and retire change nothing without --write. The key is read from FUB_API_KEY.
"""
import argparse
import datetime
import json
import os
import pathlib
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

import openhouse

HERE = pathlib.Path(__file__).parent
PLAN_FILE = HERE / "plan.json"
TEST_TAG = "kit-test"
OPTED_OUT_TAG = "Unsubscribed"
TEXT_LIMIT = 300  # Follow Up Boss caps a first text at 300 characters a line.
# Days that consent lasts under Canada's anti spam law when nobody has ticked a box.
CONSENT_DAYS = {"implied_inquiry": 183, "implied_business": 730}
EXPRESS = ("express", "express_voicemail")
MERGE_FIELDS = {"contact_first_name", "agent_first_name", "agent_name", "agent_phone", "agent_email",
                "company_name", "greeting_time", "inquiry_address"}
CUSTOM_FIELDS = (("Consent basis", "customConsentBasis", "text"), ("Consent date", "customConsentDate", "date"))


class ApiError(RuntimeError):
    pass


class Api(openhouse.Client):
    """The sign-in's client, plus waiting when told to and reading every page."""

    sleep = staticmethod(time.sleep)

    def call(self, method, path, params=None, body=None):
        for attempt in range(6):
            try:
                return super().call(method, path, params, body)
            except urllib.error.HTTPError as error:
                detail = error.read().decode(errors="replace")[:300]
                wait = error.headers.get("Retry-After")
                error.close()
                if error.code != 429 or attempt == 5:
                    raise ApiError("%s %s answered %s: %s" % (method, path, error.code, detail)) from None
                self.sleep(min(float(wait or 10), 30))

    def every(self, path, key, params=None):
        rows = []
        while True:
            _, body = self.call("GET", path, dict(params or {}, limit=100, offset=len(rows)))
            page = body.get(key) or []
            rows += page
            if not page or len(rows) >= body["_metadata"]["total"]:
                return rows


def load_plan(path=PLAN_FILE):
    return json.loads(pathlib.Path(path).read_text(encoding="utf-8"))


def unsubscribe_url(plan):
    return plan["site_url"].rstrip("/") + "/unsubscribe"


def render_email(template, plan):
    """The template as Follow Up Boss stores it, with the sender and the way out on every one."""
    sender = plan["sender"]
    parts = ["<p>%s</p>" % text for text in template["paragraphs"]]
    video = template.get("video")
    if video:
        picture = ('<img src="%s" width="480" alt="%s"><br>' % (video["picture"], video["label"])
                   if video.get("picture") else "")
        parts.insert(-1, '<p><a href="%s">%s&#9654; %s</a></p>' % (video["url"], picture, video["label"]))
    parts.append('<p>%s, %s. %s, %s.<br>You are getting this because you asked us about real estate. '
                 '<a href="%s">Unsubscribe</a> at any time, or reply with the word unsubscribe.</p>'
                 % (sender["business"], sender["mailing_address"], sender["email"], sender["phone"],
                    unsubscribe_url(plan)))
    return {"name": template["name"], "subject": template["subject"], "body": "".join(parts)}


def render_text(template, plan):
    footer = " %%agent_first_name%%, %s. Opt out: %s" % (plan["sender"]["business"], unsubscribe_url(plan))
    return {"name": template["name"], "message": template["message"] + footer}


def check(plan):
    """Everything wrong with the plan file, as sentences. An empty list means it may be loaded."""
    problems = []
    sender = plan.get("sender", {})
    for field in ("business", "mailing_address", "email", "phone"):
        if not sender.get(field, "").strip():
            problems.append("the sender has no %s, which every commercial message has to carry" % field)
    if problems:
        return problems
    emails = {t["name"]: render_email(t, plan) for t in plan["email_templates"]}
    texts = {t["name"]: render_text(t, plan) for t in plan["text_templates"]}
    if len(emails) != len(plan["email_templates"]) or len(texts) != len(plan["text_templates"]):
        problems.append("two templates share a name, so one would overwrite the other")
    for name, rendered in list(emails.items()) + list(texts.items()):
        words = " ".join(str(value) for value in rendered.values())
        for field in re.findall(r"%([a-z_]+)%", words):
            if field not in MERGE_FIELDS:
                problems.append("%s uses %%%s%%, which is not a merge field" % (name, field))
    for name, rendered in texts.items():
        longest = re.sub(r"%[a-z_]+%", "x" * 11, rendered["message"])
        if len(longest) > TEXT_LIMIT:
            problems.append("%s is %d characters with names filled in, over %d" % (name, len(longest), TEXT_LIMIT))
    used = set()
    for seq in plan["sequences"]:
        where = seq["plan"]
        if seq.get("consent") not in EXPRESS and seq.get("consent") not in CONSENT_DAYS:
            problems.append("%s has no consent basis" % where)
            continue
        if seq["test_person"] not in plan["test_people"]:
            problems.append("%s has no test person" % where)
        days = [step["day"] for step in seq["steps"]]
        if days != sorted(days):
            problems.append("%s has steps out of day order" % where)
        window = CONSENT_DAYS.get(seq["consent"])
        if window and days and max(days) > window:
            problems.append("%s still sends on day %d, after implied consent ends on day %d"
                            % (where, max(days), window))
        wanted = [(step["do"], step.get("template")) for step in seq["steps"]]
        if seq.get("first_text"):
            wanted.append(("text_task", seq["first_text"]))
        for do, template in wanted:
            if do == "voicemail" and seq["consent"] != "express_voicemail":
                problems.append("%s drops a voicemail without a voicemail consent box" % where)
            if do in ("email", "text_task"):
                known = emails if do == "email" else texts
                if template not in known:
                    problems.append("%s uses the template %s, which is not in the plan" % (where, template))
                used.add(template)
    for name in list(emails) + list(texts):
        if name not in used:
            problems.append("no sequence uses the template %s" % name)
    return problems


def same(wanted, found):
    return all(" ".join(str(found.get(k, "")).split()) == " ".join(v.split()) for k, v in wanted.items())


TEMPLATE_KINDS = (
    ("email template", "/templates", "templates", "email_templates", render_email),
    ("text template", "/textMessageTemplates", "textmessagetemplates", "text_templates", render_text),
)


def apply(api, plan, write):
    """Create what is missing, update what differs, leave the rest. Matched by name."""
    done = []
    fields = {row["name"] for row in api.every("/customFields", "customfields")}
    for label, name, kind in CUSTOM_FIELDS:
        if name in fields:
            done.append(("field", label, "unchanged"))
            continue
        if write:
            api.call("POST", "/customFields", body={"label": label, "type": kind})
        done.append(("field", label, "create"))
    for kind, path, key, section, render in TEMPLATE_KINDS:
        found = {row["name"]: row for row in api.every(path, key)}
        for template in plan[section]:
            wanted = render(template, plan)
            row = found.get(wanted["name"])
            if row is None:
                if write:
                    api.call("POST", path, body=wanted)
                done.append((kind, wanted["name"], "create"))
                continue
            if "body" in wanted and "body" not in row:
                _, row = api.call("GET", "%s/%s" % (path, row["id"]))
            if same(wanted, row):
                done.append((kind, wanted["name"], "unchanged"))
                continue
            if write:
                api.call("PUT", "%s/%s" % (path, row["id"]), body=wanted)
            done.append((kind, wanted["name"], "update"))
    return done


def find_person(api, email):
    """Every person on this email, Trash included, so a second one is never missed or made."""
    _, body = api.call("GET", "/people", {"email": email, "includeTrash": "true", "limit": 10, "fields":
                       "id,firstName,tags,stage,source,emails,customConsentBasis,customConsentDate"})
    return body.get("people") or []


def plan_id(plans, seq, stand_in):
    """The id of this sequence's action plan, or a ready made one when told to stand in."""
    if seq["plan"] in plans:
        return plans[seq["plan"]], seq["plan"]
    if stand_in and seq["stand_in"] in plans:
        return plans[seq["stand_in"]], seq["stand_in"] + " (stand-in)"
    return None, None


def post_form(url, fields):
    data = urllib.parse.urlencode(fields).encode()
    # A named agent, because Cloudflare refuses Python's default one.
    request = urllib.request.Request(url, data=data, headers={"User-Agent": "fubkit-test/1"})
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return response.status
    except urllib.error.HTTPError as error:
        error.close()
        return error.code


def resume(api, person_id):
    for row in api.every("/actionPlansPeople", "actionPlansPeople", {"personId": person_id}):
        if row["status"] == "Paused":
            api.call("PUT", "/actionPlansPeople/%s" % row["id"], body={"status": "Running"})


def mark_test_person(api, row, change=None):
    """Tags a made-up lead so it can be retired later, and brings it back if an earlier run retired it."""
    change = dict({"tags": [TEST_TAG]}, **(change or {}))
    retired = row.get("stage") == "Trash"
    if retired:
        change.setdefault("stage", "Lead")
    api.call("PUT", "/people/%s" % row["id"], {"mergeTags": "true"}, change)
    # Trash pauses a lead's plans and leaving it does not restart them. Someone who unsubscribed stays paused.
    if retired and OPTED_OUT_TAG not in row.get("tags", []):
        resume(api, row["id"])


def sign_up(api, plan, seq, group, person, today):
    """Puts one made-up lead in the way that sequence's leads really arrive, without the sign-in page."""
    record = {"firstName": person["first_name"], "lastName": person["last_name"],
              "emails": [{"value": person["email"]}], "phones": [{"value": person["phone"]}]}
    found = find_person(api, person["email"])
    stage = seq["starts"].get("stage")
    if not found and stage:
        api.call("POST", "/people", body=dict(record, stage=stage, source="Follow up kit test"))
    elif not found:
        api.call("POST", "/events", body={
            "source": seq["source"], "system": api.system, "type": seq["event"], "person": record,
            "message": "Made-up lead from the follow up kit test"})
    found = find_person(api, person["email"])
    if len(found) == 1:
        voicemail = any(s["consent"] == "express_voicemail" for s in group)
        basis = "express: email, text" + (", voicemail" if voicemail else "") if seq["consent"] in EXPRESS \
            else seq["consent"].replace("_", " ")
        change = {"tags": sorted({TEST_TAG, *(t for s in group for t in s["tags"])}),
                  "customConsentBasis": basis, "customConsentDate": today}
        if stage:
            change["stage"] = stage
        mark_test_person(api, found[0], change)


def merged(api, kind, template_id, person_id, person):
    """The template as Follow Up Boss would fill it for this person. A preview: nothing is sent."""
    name = person["first_name"] + " " + person["last_name"]
    if kind == "email template":
        _, body = api.call("POST", "/templates/merge", body={
            "templateId": template_id, "mergePersonId": person_id,
            "recipients": {"to": [{"name": name, "email": person["email"]}]}})
        body = json.loads(body) if isinstance(body, str) else body
        return body.get("subject", "") + " " + body.get("body", "")
    # The text merge wants personId where the email one wants mergePersonId; the wrong one merges a blank name.
    _, body = api.call("POST", "/textMessageTemplates/merge", body={
        "templateId": template_id, "personId": person_id,
        "recipients": {"to": [{"name": name, "phone": person["phone"]}]}})
    return body.get("mergedTemplate", "")


def read_back(api, seq, person, plans, stand_in, ids, report):
    """Every claim about one lead in one sequence, each read from the account."""
    who = seq["id"]
    found = find_person(api, person["email"])
    report(who, "exactly one person has this email", len(found) == 1, "%d found" % len(found))
    if len(found) != 1:
        return
    row = found[0]
    missing = [tag for tag in seq["tags"] + [TEST_TAG] if tag not in row.get("tags", [])]
    report(who, "tags are on the person", not missing, "missing " + ", ".join(missing) if missing else
           ", ".join(row["tags"]))
    basis = str(row.get("customConsentBasis") or "")
    wanted = "express" if seq["consent"] in EXPRESS else seq["consent"].replace("_", " ")
    report(who, "consent basis and date are recorded", basis.startswith(wanted) and bool(row.get("customConsentDate")),
           "%s, %s" % (basis or "nothing", row.get("customConsentDate") or "no date"))
    if seq["starts"].get("stage"):
        report(who, "stage is " + seq["starts"]["stage"], row.get("stage") == seq["starts"]["stage"], row.get("stage"))
    else:
        _, body = api.call("GET", "/events", {"personId": row["id"], "limit": 100})
        types = [event["type"] for event in body.get("events") or []]
        report(who, "the %s event is on the timeline" % seq["event"], seq["event"] in types,
               "%d events" % len(types))
    wanted_id, label = plan_id(plans, seq, stand_in)
    if wanted_id is None:
        report(who, "action plan is running", False, "%s is not built yet: see the build sheet" % seq["plan"])
    else:
        rows = [r for r in api.every("/actionPlansPeople", "actionPlansPeople", {"personId": row["id"]})
                if r["actionPlanId"] == wanted_id]
        report(who, "action plan is running, on the person once", len(rows) == 1 and rows[0]["status"] == "Running",
               "%s, %s" % (label, rows[0]["status"]) if rows else "not on " + label)
    templates = [("email template", s["template"]) for s in seq["steps"] if s["do"] == "email"]
    templates += [("text template", s["template"]) for s in seq["steps"] if s["do"] == "text_task"]
    templates += [("text template", seq["first_text"])] if seq.get("first_text") else []
    bad = []
    for kind, name in templates:
        if (kind, name) not in ids:
            bad.append(name + " is not in the account")
            continue
        words = merged(api, kind, ids[(kind, name)], row["id"], person)
        if re.search(r"%[a-z_]+%", words) or person["first_name"] not in words:
            bad.append(name + " did not fill in")
    if templates:
        report(who, "templates fill in for this person", not bad, "; ".join(bad) or "%d merged" % len(templates))
    _, body = api.call("GET", "/textMessages", {"personId": row["id"]})
    report(who, "no text has been sent", body["_metadata"]["total"] == 0, "%d texts" % body["_metadata"]["total"])


def run_test(api, plan, stand_in, worker_url, today, report):
    """Every sequence with a made-up lead. With a worker URL the open house leads go through the live page."""
    plans = {row["name"]: row["id"] for row in api.every("/actionPlans", "actionPlans")}
    ids = {(kind, row["name"]): row["id"] for kind, path, key, _, _ in TEMPLATE_KINDS for row in api.every(path, key)}
    listing = plan["listings"][0]["id"]
    groups = {}
    for seq in plan["sequences"]:
        groups.setdefault(seq["test_person"], []).append(seq)
    for key, group in groups.items():
        person, first = plan["test_people"][key], group[0]
        through_page = bool(worker_url) and first["starts"]["by"] == "signin"
        if through_page:
            url = openhouse.form_url(worker_url, listing)
            form = dict(person, consent="yes")
            if any(s["consent"] == "express_voicemail" for s in group):
                form["voicemail"] = "yes"
            for attempt in ("first", "second"):
                status = post_form(url, form)
                report(first["id"], "the live page takes the %s sign-in" % attempt, status == 200, "HTTP %s" % status)
            found = find_person(api, person["email"])
            if len(found) == 1:
                mark_test_person(api, found[0])
        else:
            sign_up(api, plan, first, group, person, today)
        for seq in group:
            found = find_person(api, person["email"])
            wanted_id, _ = plan_id(plans, seq, stand_in)
            if not through_page and wanted_id and len(found) == 1 \
                    and not openhouse.on_plan(api, found[0]["id"], wanted_id):
                api.call("POST", "/actionPlansPeople", body={"personId": found[0]["id"], "actionPlanId": wanted_id})
            read_back(api, seq, person, plans, stand_in, ids, report)
    if worker_url:
        check_no_consent(api, plan, worker_url, listing, report)
        check_opt_out(api, plan, worker_url, listing, report)


def check_no_consent(api, plan, worker_url, listing, report):
    person, who = plan["test_people"]["no_follow_up"], "no_box_ticked"
    status = post_form(openhouse.form_url(worker_url, listing), person)
    report(who, "the live page takes the sign-in", status == 200, "HTTP %s" % status)
    found = find_person(api, person["email"])
    report(who, "the visitor is saved once", len(found) == 1, "%d found" % len(found))
    if len(found) == 1:
        mark_test_person(api, found[0])
        rows = api.every("/actionPlansPeople", "actionPlansPeople", {"personId": found[0]["id"]})
        report(who, "no action plan was started", not rows, "%d plans" % len(rows))


def check_opt_out(api, plan, worker_url, listing, report):
    person, who = plan["test_people"]["opts_out"], "unsubscribe"
    earlier = find_person(api, person["email"])
    if len(earlier) == 1 and OPTED_OUT_TAG in earlier[0].get("tags", []):
        # Each run has to start from someone who has not unsubscribed, or the pause below proves nothing.
        kept = [tag for tag in earlier[0]["tags"] if tag != OPTED_OUT_TAG]
        api.call("PUT", "/people/%s" % earlier[0]["id"], body={"tags": kept, "stage": "Lead"})
        resume(api, earlier[0]["id"])
    post_form(openhouse.form_url(worker_url, listing), dict(person, consent="yes"))
    found = find_person(api, person["email"])
    if len(found) != 1:
        report(who, "the visitor signed in", False, "%d found" % len(found))
        return
    person_id = found[0]["id"]
    before = api.every("/actionPlansPeople", "actionPlansPeople", {"personId": person_id})
    status = post_form(worker_url.rstrip("/") + "/unsubscribe", {"contact": person["email"]})
    report(who, "the live page takes the request", status == 200, "HTTP %s" % status)
    mark_test_person(api, find_person(api, person["email"])[0])
    row = find_person(api, person["email"])[0]
    report(who, "the person is tagged " + OPTED_OUT_TAG, OPTED_OUT_TAG in row["tags"], ", ".join(row["tags"]))
    report(who, "consent reads withdrawn", row.get("customConsentBasis") == "withdrawn",
           str(row.get("customConsentBasis")))
    after = api.every("/actionPlansPeople", "actionPlansPeople", {"personId": person_id})
    running = sum(1 for r in before if r["status"] == "Running")
    report(who, "their action plans are paused", running > 0 and all(r["status"] == "Paused" for r in after),
           "%d running before, now %s" % (running, ", ".join(r["status"] for r in after) or "none"))
    post_form(openhouse.form_url(worker_url, listing), dict(person, consent="yes"))
    again = api.every("/actionPlansPeople", "actionPlansPeople", {"personId": person_id})
    report(who, "signing in again does not restart anything",
           len(again) == len(after) and all(r["status"] == "Paused" for r in again),
           ", ".join(r["status"] for r in again) or "none")


def retire(api, plan, write):
    """Trash is a stage in Follow Up Boss, so a retired test lead can be brought back."""
    moved = []
    for person in plan["test_people"].values():
        for row in find_person(api, person["email"]):
            if TEST_TAG in row.get("tags", []) and row.get("stage") != "Trash":
                if write:
                    api.call("PUT", "/people/%s" % row["id"], body={"stage": "Trash"})
                moved.append(person["email"])
    return moved


def step_line(step):
    if step["do"] == "email":
        return "Send email, template **%s**" % step["template"]
    if step["do"] == "text_task":
        return "Create task: \"Send the text template %s\"" % step["template"]
    if step["do"] == "task":
        return "Create task: \"%s\"" % step["text"]
    return "Add tag **%s**" % step["tag"]


def consent_words(basis):
    return {"express": "express, the visitor ticked the email and text box",
            "express_voicemail": "express, the visitor ticked the voicemail box",
            "implied_inquiry": "implied by their inquiry, which lasts 6 months",
            "implied_business": "implied by the business you did together, which lasts 2 years"}[basis]


def sheet(plan):
    """The build sheet: what only a signed in account owner or admin can click, from the plan file."""
    site = plan["site_url"].rstrip("/")
    out = [
        "# Follow Up Boss build sheet", "",
        "Generated by `python fubkit.py sheet` from `plan.json`. Edit the plan file, not this page.", "",
        "The API creates the templates, the consent fields and the leads. It has no call that creates an action plan, "
        "an automation or a Lead Flow rule, so an account owner or admin clicks those in once.", "",
        "## Before you start", "",
        "1. `python fubkit.py apply --write`, so every template named below already exists.",
        "2. Open the Admin menu. If it offers **Action Plans**, follow this page as written. If the account has moved "
        "to Automations 2.0, action plans can no longer be created or started: build the same steps and days there. "
        "The sign-in page and the test can no longer start them either: Follow Up Boss marks that API call for "
        "retirement and starting a 2.0 automation needs a registered system. I have not seen the 2.0 screens, so no "
        "clicks are written for them.",
        "3. Edit the `sender` block in `plan.json` to the real business name, mailing address, email and phone, run "
        "`apply --write` again, and set `DEMO = \"0\"` and `STAND_IN = \"0\"` in `wrangler.toml` before real visitors.",
        "4. Follow Up Boss asks anyone connecting to it for a customer to register their system first "
        "(https://apps.followupboss.com/system-registration). Put the key it gives in `FUB_SYSTEM_KEY`.",
        "", "## Action plans", "",
        "Open **Admin > Action Plans > + Action Plan** once for each plan. Name it exactly as below, because the "
        "sign-in page and the test find a plan by its name. Tick **Automatically pause this action plan when the "
        "lead responds**, add the steps, then **Save**. \"Run\" counts from the step before.",
    ]
    for seq in plan["sequences"]:
        out += ["", "### " + seq["plan"], "", "| Step | Run after the previous step | Day | Action |",
                "|---|---|---|---|"]
        last = 0
        for number, step in enumerate(seq["steps"], 1):
            out.append("| %d | %d days | %d | %s |" % (number, step["day"] - last, step["day"], step_line(step)))
            last = step["day"]
        out += ["", "Consent this plan relies on: %s." % consent_words(seq["consent"])]
        if seq["starts"]["by"] == "signin":
            out.append("Started by: the sign-in page, only for a visitor who ticked the box for it. Do not also "
                       "attach this plan to a Lead Flow rule, or it would start for people who ticked nothing.")
        elif seq["starts"]["by"] == "lead_flow":
            out.append("Started by: **Admin > Lead Flow**, pencil icon on %s, choose this action plan and save."
                       % seq["starts"]["source"])
        else:
            out.append("Started by: an automation (below).")
    out += ["", "## Automations", "",
            "**Admin > Automations > + Add Automation** (owner or admin only). Automations do not run for new leads, "
            "which is why new leads are handled by Lead Flow above.", "",
            "| Name | Trigger | Condition | Action |", "|---|---|---|---|"]
    for seq in plan["sequences"]:
        if seq["starts"]["by"] == "automation":
            out.append("| %s | Stage Changed to %s | Tag is not %s | Action plan: %s |"
                       % (seq["plan"], seq["starts"]["stage"], OPTED_OUT_TAG, seq["plan"]))
    out += ["", "## First text to a new lead", "",
            "Follow Up Boss has no drip texting of its own. It does send one automatic first text: **Admin > Lead "
            "Flow**, pencil icon on the source, **+ Add Initial Text Message** on the rule, pick the template, set "
            "the delay and the sending number, then save. Every later text in the plans above is a task, so a person "
            "sends it.", "", "| Lead source | Template |", "|---|---|"]
    for seq in plan["sequences"]:
        if seq.get("first_text"):
            source = seq["source"] if seq["starts"]["by"] == "signin" else seq["starts"]["source"]
            out.append("| %s | %s |" % (source, seq["first_text"]))
    out += ["", "Leave the source **Open house QR (no follow up)** with no text and no plan: those visitors ticked "
            "nothing. For automatic text sequences, Follow Up Boss lists partner add-ons (Agent Legend, CallAction, "
            "Leadngage, StreetText, Texting Betty); none was tried here."]
    voicemail = [s for s in plan["sequences"] if s["consent"] == "express_voicemail"]
    out += ["", "## Ringless voicemail through Zapier", "",
            "Follow Up Boss has no voicemail drop of its own. The plan adds a tag, Zapier sees the tag and asks "
            "slybroadcast to drop the recording. Only visitors who ticked the voicemail box are ever on that plan, "
            "so the Zap needs no filter and stays at two steps, which Zapier's free plan allows (100 tasks a month).",
            "",
            "1. Record the message as mp3, wav or m4a and upload it to slybroadcast. Words to read: "
            + " ".join('"%s"' % s["voicemail_script"] for s in voicemail),
            "2. Zapier, **Create Zap**. Trigger: **Follow Up Boss**, **Tag Added to Contact**, tag **Send voicemail**.",
            "3. Action: **Slybroadcast**, **Start New Campaign Using an Audio File** (or **Audio URL**). Fill Audio, "
            "Destination Number from the contact's phone, Caller ID (your own number), Campaign Start Time in "
            "business hours, and Send to Mobile Phones Only.",
            "4. Test once with your own phone before turning it on. Whether the trigger fires for a tag added by an "
            "action plan step has not been checked here.",
            "",
            "The law: Canada's regulator opened a review in June 2026 of whether voicemail drops fall under its calling "
            "rules, and no decision was found on 2026-12-31. Treat a drop like an automated call: only people who "
            "ticked the box, with your name and a call back number in the recording.",
            "",
            "Prices read on 2026-12-31, in USD: slybroadcast 100 delivered voicemails for $8 a month (3 month minimum "
            "under its terms), or $12 per 100 pay as you go. Zapier Professional, needed only past two steps or 100 tasks, from $19.99 a month billed "
            "annually.",
            "", "## Video email", "",
            "Built in already: the template **Open house 3 - video** carries a play link. Change its `video` entry in "
            "`plan.json` to the real recording (and add `picture` with a still image address), then `apply --write`. "
            "It costs nothing and reports no views.",
            "",
            "For view tracking, BombBomb connects to Follow Up Boss directly, without Zapier, and its videos go into "
            "the same email templates. Set it up from the BombBomb account. BombBomb Pro is $56 a user a month billed "
            "annually, $70 monthly (read 2026-12-31). The connection was not tried here.",
            "", "## Open house sign-in", "",
            "1. Run `python fubkit.py qr` and print the code for the listing. It opens " + site + "/signin?listing=...",
            "2. A new listing is one more entry under `listings` in `plan.json`, then `npx wrangler deploy` and "
            "`python fubkit.py qr`.",
            "3. Unsubscribe link in every message: " + site + "/unsubscribe. It tags the person, records consent as "
            "withdrawn and pauses their running plans. A reply asking to unsubscribe still has to be acted on by "
            "hand within 10 business days: paste the address into that page.",
            "", "## Test before going live", "",
            "`python fubkit.py test --write --worker-url " + site + "` with `DEMO = \"1\"`, then "
            "`python fubkit.py retire --write` to move the made-up leads to Trash. Read every line of the report: "
            "a plan that is not built yet shows as FAIL.", ""]
    return "\n".join(out)


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["check", "apply", "test", "sheet", "qr", "retire"])
    parser.add_argument("--plan", default=str(PLAN_FILE))
    parser.add_argument("--write", action="store_true", help="change the account; without it nothing is written")
    parser.add_argument("--stand-in", action="store_true",
                        help="test with a ready made action plan where ours is not built yet")
    parser.add_argument("--worker-url", help="send the open house test leads through this live sign-in page")
    parser.add_argument("--out", help="file for the build sheet, folder for the QR codes, or file for the report")
    args = parser.parse_args(argv)
    plan = load_plan(args.plan)
    problems = check(plan)
    if problems:
        print("\n".join("PROBLEM: " + p for p in problems))
        return 1
    if args.command == "check":
        print("plan is sound: %d email templates, %d text templates, %d sequences"
              % (len(plan["email_templates"]), len(plan["text_templates"]), len(plan["sequences"])))
        return 0
    if args.command == "sheet":
        pathlib.Path(args.out or HERE / "BUILD_SHEET.md").write_bytes(sheet(plan).encode())
        print("build sheet written")
        return 0
    if args.command == "qr":
        for path in openhouse.write_codes(plan["listings"], plan["site_url"], args.out or HERE / "qr"):
            print(path)
        return 0
    key = os.environ.get("FUB_API_KEY")
    if not key:
        print("Set FUB_API_KEY first.", file=sys.stderr)
        return 2
    api = Api(key, os.environ.get("FUB_BASE_URL", openhouse.BASE_URL), system_key=os.environ.get("FUB_SYSTEM_KEY"))
    mode = "" if args.write else " (dry run, nothing written; add --write)"
    try:
        if args.command == "apply":
            done = apply(api, plan, args.write)
            for kind, name, action in done:
                print("%-9s %-14s %s" % (action, kind, name))
            counts = {a: sum(1 for d in done if d[2] == a) for a in ("create", "update", "unchanged")}
            print("create %(create)d, update %(update)d, unchanged %(unchanged)d" % counts + mode)
            return 0
        if args.command == "retire":
            moved = retire(api, plan, args.write)
            print("\n".join(moved))
            print("%d test leads to Trash%s" % (len(moved), mode))
            return 0
        if not args.write:
            plans = {row["name"]: row["id"] for row in api.every("/actionPlans", "actionPlans")}
            for seq in plan["sequences"]:
                _, label = plan_id(plans, seq, args.stand_in)
                print("%-22s lead %s, plan %s" % (seq["id"], plan["test_people"][seq["test_person"]]["email"],
                                                  label or seq["plan"] + " NOT BUILT"))
            print("dry run, nothing written; add --write")
            return 0
        lines, failed = [], []

        def report(who, claim, ok, detail):
            lines.append("%s  %-22s %s: %s" % ("PASS" if ok else "FAIL", who, claim, detail))
            print(lines[-1], flush=True)
            if not ok:
                failed.append(claim)

        run_test(api, plan, args.stand_in, args.worker_url, datetime.date.today().isoformat(), report)
        lines.append("%d passed, %d failed" % (len(lines) - len(failed), len(failed)))
        print(lines[-1])
        if args.out:
            pathlib.Path(args.out).write_bytes(("\n".join(lines) + "\n").encode())
        return 1 if failed else 0
    except (ApiError, urllib.error.URLError) as error:
        print("stopped: %s" % error, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
