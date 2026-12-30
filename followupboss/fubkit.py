"""Load a follow up plan into Follow Up Boss through its official API, then prove it worked.

`python fubkit.py check`            is the plan file sound and lawful to send (no account needed)
`python fubkit.py preflight`        what the account still lacks before anything can be sent
`python fubkit.py apply --write`    create the templates and consent fields; `--overwrite` replaces edited wording
`python fubkit.py consent --csv f`  record the consent basis and date of contacts already there or imported
`python fubkit.py test --write`     put made-up leads through every sequence and read them back
`python fubkit.py sheet`            the build sheet for the steps only the account owner can click
`python fubkit.py qr`               one QR code per listing, pointing at the sign-in page
`python fubkit.py retire --write`   move the made-up test leads to the Trash stage

apply, consent, test and retire change nothing without --write. The key is read from FUB_API_KEY.
"""
import argparse
import csv
import datetime
import json
import os
import pathlib
import re
import sys
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request

import openhouse

HERE = pathlib.Path(__file__).parent
PLAN_FILE = HERE / "plan.json"
TEST_TAG = "kit-test"
OPTED_OUT_TAG = "Unsubscribed"
SYSTEM = "open-house-signin"
# The builder's own demonstration address, which no other business may send its people to.
SAMPLE_SITE = "openhouse-signin.dcruz-666.workers.dev"
# The word in a consent file, and what is written on the person.
CONSENT_WORDS = {"inquiry": "implied inquiry", "purchase": "implied business", "express": "express: email, text"}
TEXT_LIMIT = 300  # Follow Up Boss caps a first text at 300 characters a line.
# Days that consent lasts under Canada's anti spam law when nobody has ticked a box.
CONSENT_DAYS = {"implied_inquiry": 183, "implied_business": 730}
EXPRESS = ("express", "express_voicemail")
MERGE_FIELDS = {"contact_first_name", "agent_first_name", "agent_name", "agent_phone", "agent_email",
                "company_name", "greeting_time", "inquiry_address", "custom_listing_video"}
CUSTOM_FIELDS = (("Consent basis", "customConsentBasis", "text"), ("Consent date", "customConsentDate", "date"),
                 ("Listing video", "customListingVideo", "text"))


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


def fill(text, plan):
    """{business}, {brokerage} and {phone} are read from the sender, so each is typed once."""
    return re.sub(r"\{(business|brokerage|phone)\}", lambda found: plan["sender"][found[1]], text)


def render_email(template, plan):
    """The template as Follow Up Boss stores it, with the sender and the way out on every one."""
    sender = plan["sender"]
    parts = ["<p>%s</p>" % text for text in template["paragraphs"]]
    video = template.get("video")
    if video:
        # One template for every listing: the person's own field says which home, and the page sends them on.
        url = plan["site_url"].rstrip("/") + "/video?home=%custom_listing_video%"
        parts.insert(-1, '<p><a href="%s">&#9654; %s</a></p>' % (url, video["label"]))
    parts.append('<p>%s, %s, %s. %s, %s.<br>You are getting this because you asked us about real estate. '
                 '<a href="%s">Unsubscribe</a> at any time, or reply with the word unsubscribe.</p>'
                 % (sender["business"], sender["brokerage"], sender["mailing_address"], sender["email"],
                    sender["phone"], unsubscribe_url(plan)))
    return {"name": template["name"], "subject": template["subject"], "body": "".join(parts)}


def render_text(template, plan):
    footer = " %%agent_first_name%%, %s, %s. Reply STOP to unsubscribe, or: %s" % (
        plan["sender"]["business"], plan["sender"]["brokerage"].rstrip("."), unsubscribe_url(plan))
    return {"name": template["name"], "message": template["message"] + footer}


def demo_on(config):
    """Whether the Worker's config still keeps real people out."""
    return tomllib.loads(pathlib.Path(config).read_text(encoding="utf-8")).get("vars", {}).get("DEMO") == "1"


def samples(plan):
    """What is still made up. Harmless in a demonstration, never to be sent to a real person."""
    sender, found = plan["sender"], []
    for field in ("business", "brokerage", "mailing_address"):
        if "sample" in sender[field].lower():
            found.append("the sender's %s is still the sample one" % field)
    if re.search(r"@(example\.(com|net|org)|[^@]*\.(test|example|invalid))$", sender["email"].strip().lower()):
        found.append("the sender's email is still a sample address")
    if re.search(r"555\D*01\d\d\s*$", sender["phone"]):
        found.append("the sender's phone is still a made-up 555-01 number")
    if SAMPLE_SITE in plan["site_url"]:
        found.append("site_url is still the sample site")
    for listing in plan["listings"]:
        if "sample" in (listing["property"]["street"] + listing["property"].get("city", "")).lower():
            found.append("listing %s is still the sample home" % listing["id"])
        host = urllib.parse.urlsplit(listing.get("video", "")).hostname or ""
        if re.search(r"(^|\.)example(\.(com|net|org))?$", host):
            found.append("listing %s still has an example video link" % listing["id"])
    return found


def listing_problems(plan):
    problems = []
    wants_video = any(t.get("video") for t in plan["email_templates"])
    for listing in plan["listings"]:
        if wants_video and not listing.get("video", "").startswith("https://"):
            problems.append("listing %s has no https video link, which the day 14 open house email needs"
                            % listing["id"])
        if "open" in listing:
            try:
                start, end = (datetime.datetime.fromisoformat(listing["open"][k]) for k in ("from", "to"))
                if not (start.tzinfo and end.tzinfo and start < end):
                    raise ValueError
            except (KeyError, TypeError, ValueError):
                problems.append("listing %s needs open from and to as dated times with an offset, from first"
                                % listing["id"])
    if not (isinstance(plan.get("daily_cap"), int) and plan["daily_cap"] > 0):
        problems.append("daily_cap has to be a number above zero")
    return problems


def check(plan, live=False):
    """Everything wrong with the plan file, as sentences. An empty list means it may be loaded."""
    problems = []
    sender = plan.get("sender", {})
    for field in ("business", "brokerage", "mailing_address", "email", "phone"):
        if not sender.get(field, "").strip():
            problems.append("the sender has no %s, which every commercial message has to carry" % field)
    if problems:
        return problems
    if live:
        problems += samples(plan)
    problems += listing_problems(plan)
    spoken = [("the follow up box", plan["consent_wording"]["follow_up"], ("business", "brokerage")),
              ("the voicemail box", plan["consent_wording"]["voicemail"], ("business",))]
    spoken += [("the voicemail script", s["voicemail_script"], ("business", "brokerage", "phone"))
               for s in plan["sequences"] if "voicemail_script" in s]
    for where, words, needed in spoken:
        for name in needed:
            if "{%s}" % name not in words:
                problems.append("%s does not take {%s} from the sender" % (where, name))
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


def differences(wanted, found):
    """Where the account's wording and the plan's part ways, one line a field. Empty when they match."""
    lines = []
    for key, value in wanted.items():
        mine, theirs = " ".join(value.split()), " ".join(str(found.get(key, "")).split())
        if mine != theirs:
            at = next((i for i, (a, b) in enumerate(zip(mine, theirs)) if a != b), min(len(mine), len(theirs)))
            start = max(0, at - 30)
            lines.append('%s: the account has "%s", the plan has "%s"'
                         % (key, theirs[start:at + 50], mine[start:at + 50]))
    return lines


TEMPLATE_KINDS = (
    ("email template", "/templates", "templates", "email_templates", render_email),
    ("text template", "/textMessageTemplates", "textmessagetemplates", "text_templates", render_text),
)


def apply(api, plan, write, overwrite=False):
    """Create what is missing and leave the rest. Matched by name. Wording that differs from the plan may have been
    edited in the app, so it is shown and kept unless overwrite says otherwise."""
    done = []
    fields = {row["name"] for row in api.every("/customFields", "customfields")}
    for label, name, kind in CUSTOM_FIELDS:
        if name in fields:
            done.append(("field", label, "unchanged", []))
            continue
        if write:
            api.call("POST", "/customFields", body={"label": label, "type": kind})
        done.append(("field", label, "create", []))
    for kind, path, key, section, render in TEMPLATE_KINDS:
        found = {row["name"]: row for row in api.every(path, key)}
        for template in plan[section]:
            wanted = render(template, plan)
            row = found.get(wanted["name"])
            if row is None:
                if write:
                    api.call("POST", path, body=wanted)
                done.append((kind, wanted["name"], "create", []))
                continue
            if "body" in wanted and "body" not in row:
                _, row = api.call("GET", "%s/%s" % (path, row["id"]))
            changed = differences(wanted, row)
            if not changed:
                done.append((kind, wanted["name"], "unchanged", []))
                continue
            if write and overwrite:
                api.call("PUT", "%s/%s" % (path, row["id"]), body=wanted)
            done.append((kind, wanted["name"], "update" if overwrite else "differs", changed))
    return done


def stronger(person, basis, date):
    """Why what is on file stays, or nothing when the new record should replace it."""
    current = str(person.get("customConsentBasis") or "")
    if OPTED_OUT_TAG in person.get("tags", []) or current == "withdrawn":
        return "kept: they unsubscribed"
    if current.startswith("express"):
        return "kept: express consent is on file"
    days = {name.replace("_", " "): count for name, count in CONSENT_DAYS.items()}
    if basis in days and current in days and person.get("customConsentDate"):
        ends = datetime.date.fromisoformat(person["customConsentDate"][:10]) + datetime.timedelta(days[current])
        if ends >= date + datetime.timedelta(days[basis]):
            return "kept: what is on file lasts as long"
    return ""


def record_consent(api, rows, write, today):
    """Rows of email, basis (inquiry, purchase or express) and date, for contacts already in the account."""
    done = []
    for row in rows:
        row = {str(k).strip().lower(): str(v or "").strip() for k, v in row.items() if k}
        email, basis = row.get("email", "").lower(), CONSENT_WORDS.get(row.get("basis", "").lower())
        try:
            date = datetime.date.fromisoformat(row.get("date", ""))
        except ValueError:
            date = None
        if not email or not basis or date is None or date > today:
            done.append((email or "(no email)", "refused: needs an email, a basis of inquiry, purchase or express, "
                         "and a past date as YYYY-MM-DD"))
            continue
        people = find_person(api, email)
        if not people:
            done.append((email, "not found in the account"))
        for person in people:
            kept = stronger(person, basis, date)
            if not kept and write:
                api.call("PUT", "/people/%s" % person["id"],
                         body={"customConsentBasis": basis, "customConsentDate": date.isoformat()})
            done.append((email, kept or "recorded %s, %s" % (basis, date.isoformat())))
    return done


def preflight(api, plan, system_key):
    """(ready, sentence) for each thing the account needs. What the API cannot see is left as a step to do by hand."""
    _, me = api.call("GET", "/me")
    plans = {row["name"] for row in api.every("/actionPlans", "actionPlans")}
    fields = {row["name"] for row in api.every("/customFields", "customfields")}
    missing = [seq["plan"] for seq in plan["sequences"] if seq["plan"] not in plans]
    absent = [label for label, name, _ in CUSTOM_FIELDS if name not in fields]
    return [
        (bool(me.get("connectedEmail")), "an email inbox is connected, which action plan emails are sent from"),
        (bool(me.get("phone")), "this user has a texting number, which the first text is sent from"),
        (bool(system_key), "FUB_SYSTEM_KEY is set, from registering the system"),
        (not absent, "the custom fields exist" + (": %s missing, run apply --write" % ", ".join(absent)
                                                  if absent else "")),
        (not missing, "the action plans are built" + (": %s missing" % ", ".join(missing) if missing else "")),
    ]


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
        if seq["starts"]["by"] == "signin":
            change["customListingVideo"] = plan["listings"][0]["id"]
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


def read_back(api, plan, seq, person, plans, stand_in, ids, report):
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
    videos = {t["name"] for t in plan["email_templates"] if t.get("video")}
    for kind, name in templates:
        if (kind, name) not in ids:
            bad.append(name + " is not in the account")
            continue
        words = merged(api, kind, ids[(kind, name)], row["id"], person)
        if re.search(r"%[a-z_]+%", words) or person["first_name"] not in words:
            bad.append(name + " did not fill in")
        if name in videos:
            link = "/video?home=" + plan["listings"][0]["id"]
            report(who, "the video link names the home they visited", link in words,
                   link if link in words else "not in " + name)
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
            read_back(api, plan, seq, person, plans, stand_in, ids, report)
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


def by_hand(seq):
    """The tasks a person does for each lead in this sequence, counted by kind."""
    texts = sum(1 for step in seq["steps"] if step["do"] == "text_task")
    calls = sum(1 for step in seq["steps"] if step["do"] == "task" and "call" in step["text"].lower())
    other = sum(1 for step in seq["steps"] if step["do"] == "task") - calls
    return calls, texts, other


def cost_lines(plan):
    costs = plan["costs"]
    out = ["## What it costs a month", "",
           "In USD, before tax, read on %s. Check the vendor's page before buying." % costs["read_on"], "",
           "| Needed | USD |", "|---|---|"]
    out += ["| %s | %d |" % (c["item"], c["usd"]) for c in costs["needed"]]
    needed = sum(c["usd"] for c in costs["needed"])
    out += ["| **Total needed** | **%d** |" % needed, "", "| Once a year | USD |", "|---|---|"]
    out += ["| %s | %d |" % (c["item"], c["usd"]) for c in costs["yearly"]]
    out += ["", "| Only if wanted | USD |", "|---|---|"]
    out += ["| %s | %d |" % (c["item"], c["usd"]) for c in costs["optional"]]
    out += ["", "With every optional line: **%d**." % (needed + sum(c["usd"] for c in costs["optional"]))]
    return out


def sheet(plan):
    """The build sheet: every step to go live, in order, from the plan file."""
    site = plan["site_url"].rstrip("/")
    out = [
        "# Follow Up Boss build sheet", "",
        "Generated by `python fubkit.py sheet` from `plan.json`. Edit the plan file, not this page.", "",
        "The API creates the templates, the custom fields and the leads. It has no call that creates an action plan, "
        "an automation or a Lead Flow rule, so an account owner or admin clicks those in once. Do the steps below "
        "from the top: a later one leans on an earlier one.", "",
        "## Go live, in this order", "",
        "1. Install Node 22 or later and Python 3.11 or later, run `pip install segno==1.6.6`, open a free "
        "Cloudflare account and run `npx wrangler login`.",
        "2. Register the system, which Follow Up Boss asks of anyone connecting for a customer: "
        "https://apps.followupboss.com/system-registration. Put the name it is registered under in `wrangler.toml` as "
        "`FUB_SYSTEM`, and set `FUB_SYSTEM` and `FUB_SYSTEM_KEY` in your terminal.",
        "3. In Follow Up Boss: connect each agent's email inbox, because action plan emails are sent from it; get each "
        "agent a Follow Up Boss texting number; and send from an address on your own domain, with SPF, DKIM and DMARC "
        "records set at your email provider so the mail is not marked as junk.",
        "4. Set `FUB_API_KEY` to the account owner's key (Admin > API) and run `python fubkit.py preflight`. It says "
        "what is still missing.",
        "5. Edit `plan.json`: the whole `sender` block, brokerage included, the listings, and the privacy retention "
        "line. Every listing needs a `video` link, because the day 14 open house email carries a play link: record "
        "one before you go on, even a short phone walkthrough.",
        "6. Use your own domain before any code is printed, because a printed code cannot be changed. Buy a new one "
        "used only for this page (the price is below) and add it to Cloudflare. If you use a domain you already have, "
        "moving it to Cloudflare can take your website or email down unless every DNS record is copied first, the "
        "mail records included. Then add to `wrangler.toml` a `[[routes]]` entry with `pattern = "
        "\"signin.yourdomain.ca\"` and `custom_domain = true`, set `site_url` in `plan.json` to that address, and "
        "run `python fubkit.py sheet`, so this page carries your name, number and address.",
        "7. Run `python fubkit.py check`, then `python fubkit.py apply --write` with the owner's key, since only the "
        "owner can create custom fields. Wording already in the account that differs from the plan is shown and left "
        "alone; add `--overwrite` to replace it.",
        "8. Before the Worker is deployed, record consent for the people already in the account: make a file with the "
        "columns `email,basis,date` (basis is `inquiry`, `purchase` or `express`), then `python fubkit.py consent "
        "--csv contacts.csv` to read what it would do and add `--write`. Do it again after every CSV you import. The "
        "job goes by what this records. Give past clients their purchase date: with nothing on file, a client counts "
        "from the day their client plan started, so one whose plan is more than two years old has every plan paused.",
        "9. Make a key for this kit only, signed in as the owner or an Admin: Admin > API > Create API Key. An "
        "Agent's key sees only that agent's contacts, so it is not enough. A separate Admin user for the kit also "
        "works, but it is another paid user. Deploy with `npx wrangler deploy`, which also creates the database and "
        "the five minute schedule, then `npx wrangler secret put FUB_API_KEY` with that key and "
        "`npx wrangler secret put FUB_SYSTEM_KEY`. While `DEMO = \"1\"` the job only retries made-up sign-ins and "
        "writes its weekly task, and leaves your contacts and plans alone.",
        "10. Build the action plans below. Leave the automations, the Lead Flow rules and the first texts for step "
        "13: until then the unsubscribe page takes only made-up addresses, so a real lead could not use the link in "
        "a message.",
        "11. Test while `DEMO = \"1\"`: `python fubkit.py test --write --worker-url " + site + "`, then "
        "`python fubkit.py retire --write` to move the made-up leads to Trash. The address in that command has to be "
        "your own (your `site_url`), never the sample one, because the test sends sign-ins to it. Read every line: a "
        "plan that is not built yet shows as FAIL.",
        "12. Set `DEMO = \"0\"` and `STAND_IN = \"0\"` in `wrangler.toml` and run `npx wrangler deploy`. The deploy "
        "runs `check`, which now refuses any sample name, number, address or link. From now on the job works on "
        "every contact and every action plan in the account, your own plans too: it records consent from inquiries "
        "and pauses the running plans of anyone who unsubscribed, has another agent, or whose implied consent ran "
        "out. Someone who is not in your consent file and last inquired more than six months ago gets their plans "
        "paused.",
        "13. Now switch on the automations, the Lead Flow rules and the first texts, all below. Lead Flow may list a "
        "source only after it has had a lead (not checked here), so set the first text for **Open house QR** after "
        "the test in step 11, which sends leads from that source.",
        "14. Run `python fubkit.py qr` and print the code for the listing. It opens " + site + "/signin?listing=...",
        "", "## Action plans", "",
        "Open **Admin > Action Plans > + Action Plan** once for each plan. Name it exactly as below, because the "
        "sign-in page and the test find a plan by its name. Tick **Automatically pause this action plan when the "
        "lead responds**, add the steps, then **Save**. \"Run\" counts from the step before.",
        "",
        "If the Admin menu offers no **Action Plans**, the account has moved to Automations 2.0: action plans can no "
        "longer be created or started, and the sign-in page, the test and the pauses cannot reach 2.0 automations "
        "without more work on this kit. I have not seen the 2.0 screens, so no clicks are written for them.",
    ]
    for seq in plan["sequences"]:
        out += ["", "### " + seq["plan"], "", "| Step | Run after the previous step | Day | Action |",
                "|---|---|---|---|"]
        last = 0
        for number, step in enumerate(seq["steps"], 1):
            out.append("| %d | %d days | %d | %s |" % (number, step["day"] - last, step["day"], step_line(step)))
            last = step["day"]
        out += ["", "Consent this plan relies on: %s." % consent_words(seq["consent"])]
        if seq["starts"].get("stage") == "Active Listing":
            out.append("**Pause this plan on the seller's contact as soon as they accept an offer.** The day 7 email "
                       "goes out either way.")
        if seq["starts"]["by"] == "signin":
            out.append("Started by: the sign-in page, only for a visitor who ticked the box for it. Do not also "
                       "attach this plan to a Lead Flow rule, or it would start for people who ticked nothing.")
        elif seq["starts"]["by"] == "lead_flow":
            out.append("Started by: **Admin > Lead Flow**, pencil icon on %s, choose this action plan and save. "
                       "Do this at step 13, not before."
                       % seq["starts"]["source"])
        else:
            out.append("Started by: an automation (below).")
    out += ["", "## Automations", "",
            "**Admin > Automations > + Add Automation** (owner or admin only). Automations do not run for new leads, "
            "which is why new leads are handled by Lead Flow above. Switch these on at step 13.", "",
            "| Name | Trigger | Condition | Action |", "|---|---|---|---|"]
    for seq in plan["sequences"]:
        if seq["starts"]["by"] == "automation":
            out.append("| %s | Stage Changed to %s | Tag is not %s | Action plan: %s |"
                       % (seq["plan"], seq["starts"]["stage"], OPTED_OUT_TAG, seq["plan"]))
    out += ["", "Never use an Auto Outreach choice that applies a plan to all leads: it would start follow up for "
            "people who never agreed to it.",
            "", "## First text to a new lead", "",
            "Follow Up Boss has no drip texting of its own. It does send one automatic first text, set at step "
            "13: **Admin > Lead "
            "Flow**, pencil icon on the source, **+ Add Initial Text Message** on the rule, pick the template, set "
            "the delay and the sending number, then save. Every later text in the plans above is a task, so a person "
            "sends it.", "", "| Lead source | Template |", "|---|---|"]
    for seq in plan["sequences"]:
        if seq.get("first_text"):
            source = seq["source"] if seq["starts"]["by"] == "signin" else seq["starts"]["source"]
            out.append("| %s | %s |" % (source, seq["first_text"]))
    out += ["", "Give the sources **Open house QR (no follow up)** and **Open house QR (voicemail only)** no text "
            "and no plan: those visitors did not tick the text box. For automatic text sequences, Follow Up Boss "
            "lists partner add-ons (Agent Legend, CallAction, Leadngage, StreetText, Texting Betty); none was tried "
            "here.",
            "", "## What is done by hand", "",
            "Each lead makes these tasks. A person does each one.", "",
            "| Sequence | Calls | Texts | Other |", "|---|---|---|---|"]
    out += ["| %s | %d | %d | %d |" % ((seq["plan"],) + by_hand(seq)) for seq in plan["sequences"]]
    out += ["", "**Pause after you talk.** When you reach someone by phone, from your own mobile or in person, open "
            "their contact and pause the plan. The automatic pause only sees replies that arrive in Follow Up Boss."]
    voicemail = [s for s in plan["sequences"] if s["consent"] == "express_voicemail"]
    out += ["", "## Ringless voicemail through Zapier", "",
            "Follow Up Boss has no voicemail drop of its own. The plan adds a tag, Zapier sees the tag and asks "
            "slybroadcast to drop the recording. Only visitors who ticked the voicemail box are ever on that plan, "
            "so the Zap needs no filter and stays at two steps, which Zapier's free plan allows (100 tasks a month).",
            "",
            "1. Record the message as mp3, wav or m4a and upload it to slybroadcast. Words to read: "
            + " ".join('"%s"' % fill(s["voicemail_script"], plan) for s in voicemail),
            "2. Zapier, **Create Zap**. Trigger: **Follow Up Boss**, **Tag Added to Contact**, tag **Send voicemail**.",
            "3. Action: **Slybroadcast**, **Start New Campaign Using an Audio File** (or **Audio URL**). Fill Audio, "
            "Destination Number from the contact's phone, Caller ID (your own number), Campaign Start Time in "
            "business hours, and Send to Mobile Phones Only.",
            "4. Test once with your own phone before turning it on. Whether the trigger fires for a tag added by an "
            "action plan step has not been checked here.",
            "",
            "The law: Canada's regulator opened a review in June 2026 of whether voicemail drops fall under its calling "
            "rules, and no decision was found on 2026-12-31. Treat a drop like an automated call: only people who "
            "ticked the box, with your name and a call back number in the recording."]
    out += [""] + cost_lines(plan)
    out += ["", "## Video email", "",
            "The template **Open house 3 - video** carries a play link to " + site + "/video, which sends each person "
            "to the video of the home they visited. Put each listing's recording in its `video` entry in "
            "`plan.json` and deploy; the template does not change.",
            "",
            "For view tracking, BombBomb connects to Follow Up Boss directly, without Zapier, and its videos go into "
            "the same email templates. Set it up from the BombBomb account. The connection was not tried here.",
            "", "## Each new listing", "",
            "Record the listing's video first: the deploy and the code both need its link. Add one entry under "
            "`listings` in `plan.json` with that `video` link, then `npx wrangler deploy` and `python fubkit.py qr`. To have the code work only during the open house, add "
            "`\"open\": {\"from\": \"2027-01-09T13:00:00-05:00\", \"to\": \"2027-01-09T16:00:00-05:00\"}` to the "
            "entry. The page takes at most %d sign-ins a day (`daily_cap`)." % plan["daily_cap"],
            "", "## What runs by itself", "",
            "While `DEMO = \"1\"` the job only retries made-up sign-ins and writes the weekly task. With it off, it "
            "reaches every contact and every action plan in the account, including plans you made yourself and people "
            "who never used the sign-in page.",
            "",
            "Every five minutes the Worker tries again any sign-in or unsubscribe that did not save, records implied "
            "consent for new inquiries, and pauses the running plans of anyone who unsubscribed, says they have an "
            "agent, or whose implied consent ran out. When a lead becomes a past client or a listing client, the lead "
            "plans that were running before are paused. A pause can come up to five minutes late, so an email set "
            "for day 0 may already have gone.",
            "",
            "Once a week it writes a task in Follow Up Boss with the counts, on a contact named **Open house kit "
            "Reports**. If a week passes with no such task, the job has stopped: check the key first.",
            "", "## Unsubscribes and handing over", "",
            "1. Every message links to " + site + "/unsubscribe. Any reply, call or text asking to stop: enter their "
            "email or phone number on that page, within 10 business days.",
            "2. To end the kit's access, delete its key under Admin > API (or remove the separate user, if you made "
            "one). Then `npx wrangler delete` removes the pages and the schedule.",
            ""]
    return "\n".join(out)


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["check", "preflight", "apply", "consent", "test", "sheet", "qr", "retire"])
    parser.add_argument("--plan", default=str(PLAN_FILE))
    parser.add_argument("--write", action="store_true", help="change the account; without it nothing is written")
    parser.add_argument("--overwrite", action="store_true", help="apply: replace wording that differs from the plan")
    parser.add_argument("--csv", help="consent: a file with the columns email, basis, date")
    parser.add_argument("--stand-in", action="store_true",
                        help="test with a ready made action plan where ours is not built yet")
    parser.add_argument("--worker-url", help="send the open house test leads through this live sign-in page")
    parser.add_argument("--out", help="file for the build sheet, folder for the QR codes, or file for the report")
    args = parser.parse_args(argv)
    plan = load_plan(args.plan)
    config = pathlib.Path(args.plan).with_name("wrangler.toml")
    problems = check(plan, live=not demo_on(config if config.exists() else HERE / "wrangler.toml"))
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
    api = Api(key, os.environ.get("FUB_BASE_URL", openhouse.BASE_URL), system_key=os.environ.get("FUB_SYSTEM_KEY"),
              system=os.environ.get("FUB_SYSTEM") or SYSTEM)
    mode = "" if args.write else " (dry run, nothing written; add --write)"
    try:
        if args.command == "apply":
            done = apply(api, plan, args.write, args.overwrite)
            for kind, name, action, changed in done:
                print("%-9s %-14s %s" % (action, kind, name))
                for line in changed:
                    print("          " + line)
            counts = {a: sum(1 for d in done if d[2] == a) for a in ("create", "update", "differs", "unchanged")}
            print("create %(create)d, update %(update)d, differs %(differs)d, unchanged %(unchanged)d" % counts + mode)
            if counts["differs"]:
                print("Wording that differs was left as it is in the account. Add --overwrite to replace it.")
            return 0
        if args.command == "preflight":
            found = preflight(api, plan, os.environ.get("FUB_SYSTEM_KEY"))
            for ready, sentence in found:
                print("%s  %s" % ("OK  " if ready else "TODO", sentence))
            print("By hand, because the API does not show it: the SPF, DKIM and DMARC records of the sending domain.")
            return 0 if all(ready for ready, _ in found) else 1
        if args.command == "consent":
            if not args.csv:
                print("Give --csv a file with the columns email, basis, date.", file=sys.stderr)
                return 2
            with open(args.csv, encoding="utf-8-sig", newline="") as handle:
                done = record_consent(api, list(csv.DictReader(handle)), args.write, datetime.date.today())
            for email, outcome in done:
                print("%s: %s" % (email, outcome))
            print("%d rows%s" % (len(done), mode))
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
