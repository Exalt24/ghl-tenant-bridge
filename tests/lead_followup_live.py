#!/usr/bin/env python3
# LIFESPAN: permanent
"""Runs the lead follow-up workflow (docs/lead-followup.md) in the HighLevel developer sandbox with invented
contacts and saves one run file per scenario under docs/test-runs/.

Opt in: GHL_SANDBOX_PIT_FILE names a file holding TENANT_B_PIT=<location token>. Without it the script
says so and exits 2, so CI never runs it. It sends no real message: the sandbox blocks email sending, so
every follow-up lands in the message log as failed, and that log is what is read back.

How a lead gets in. The workflow has two triggers on the same steps: Form submitted (what ships) and Contact
tag test-enquiry (the sandbox stand-in). The published form sits behind a Cloudflare "Verify you are human"
check that a script must not click, so the runs create the contact through the contacts API with the tag.
The steps after the trigger are the same ones a form submit starts.

  python tests/lead_followup_live.py            all scenarios at once, about 6 minutes
"""
import json
import os
import re
import sys
import time
import zlib
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import ghl_setup as g  # noqa: E402
import ghl_lead_followup as lf  # noqa: E402

LOC = "1VrYtmTq0g67GfzDixqN"
PIPELINE_ID = "N36fXdPJatf68zFUd0ZB"
CALENDAR_ID = "PchRTsNJux0kjHcHYhm1"
USER_ID = "bmr6rgPt1QofTI3PDGqY"
WAIT_SECONDS = 120          # the reminder wait as set in the sandbox copy (shipped value: 2 days)
DAY = datetime.now(timezone.utc).strftime("%Y-%m-%d")
OUT = HERE.parent / "docs" / "test-runs"


def now():
    return datetime.now(timezone.utc)


def iso(t):
    return t.strftime("%Y-%m-%dT%H:%M:%S.") + "%03dZ" % (t.microsecond // 1000)


class Lead:
    def __init__(self, scenario, first, last):
        self.scenario = scenario
        self.first, self.last = first, last
        self.email = "%s.%s@example.com" % (first.lower(), last.lower())
        self.id = None
        self.events = []
        self.stop = None
        self.welcome_seen = None
        self.appointment_id = None
        self.reminder_seen = None

    def log(self, what):
        self.events.append({"at": iso(now()), "what": what})


def must(status, body, what):
    if status >= 300:
        raise g.CheckFailed("%s: HTTP %s %s" % (what, status, json.dumps(body)[:200]))
    return body


def need_token():
    path = os.environ.get("GHL_SANDBOX_PIT_FILE")
    if not path:
        print("GHL_SANDBOX_PIT_FILE is not set, so the live run is skipped (exit 2).")
        sys.exit(2)
    m = re.search(r"TENANT_B_PIT=(\S+)", Path(path).read_text(encoding="utf-8"))
    if not m:
        print("no TENANT_B_PIT line in the token file")
        sys.exit(2)
    return m.group(1)


def submit(c, lead, how="the contact is created with the tag test-enquiry"):
    """The sandbox stand-in for a form submit: upsert on the email, then the trigger tag."""
    st, body = c.request("POST", "/contacts/upsert", {
        "locationId": LOC, "firstName": lead.first, "lastName": lead.last, "email": lead.email,
        "phone": "+1512555%04d" % (zlib.crc32(lead.email.encode()) % 10000), "source": "form: Lead follow-up enquiry (test)"})
    must(st, body, "contact upsert")
    lead.id = body["contact"]["id"]
    tags = body["contact"].get("tags") or []
    if "test-enquiry" in tags:
        c.request("DELETE", "/contacts/%s/tags" % lead.id, {"tags": ["test-enquiry"]})
        time.sleep(1.5)
    st, body2 = c.request("POST", "/contacts/%s/tags" % lead.id, {"tags": ["test-enquiry"]})
    must(st, body2, "trigger tag")
    lead.log("submit %s: upsert on %s (new=%s, contact %s), then tag test-enquiry" % (how, lead.email, body.get("new"), lead.id))


def wait_for(c, lead, test, seconds, what):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        got = test()
        if got:
            return got
        time.sleep(4)
    lead.log("gave up waiting for " + what)
    return None


def messages(c, lead):
    return lf.read_messages(c, LOC, lead.id, lead.email)


def welcome_at(c, lead):
    for m in messages(c, lead):
        if m["role"] == "welcome":
            return m["at"]
    return None


def reminder_at(c, lead):
    for m in messages(c, lead):
        if m["role"] == "reminder":
            return m["at"]
    return None


def start(c, lead):
    submit(c, lead)


def reply(c, lead):
    st, conv = c.request("GET", "/conversations/search?locationId=%s&contactId=%s" % (LOC, lead.id))
    cid = conv["conversations"][0]["id"]
    t = now()
    st, body = c.request("POST", "/conversations/messages/inbound", {
        "type": "Email", "conversationId": cid, "message": "Yes please, call me tomorrow.",
        "html": "<p>Yes please, call me tomorrow.</p>", "subject": "Re: Thanks for your enquiry, %s" % lead.first,
        "emailFrom": lead.email, "emailTo": "sandbox@example.com", "status": "delivered"})
    kind = "email"
    if st >= 300:
        st, body = c.request("POST", "/conversations/messages/inbound", {
            "type": "SMS", "conversationId": cid, "message": "Yes please, call me tomorrow.", "status": "delivered"})
        kind = "sms"
    must(st, body, "inbound reply")
    lead.stop = {"kind": "reply", "at": iso(t), "email": lead.email}
    lead.log("inbound %s reply posted to the conversation (conversations API, no real mail)" % kind)


def book(c, lead):
    start = now().replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    st, slots = c.request("GET", g.free_slots_path(CALENDAR_ID, start, 7, "America/Chicago"))
    must(st, slots, "free slots")
    slot = g.first_weekday_slot(slots)
    body = g.appointment_body(LOC, CALENDAR_ID, lead.id, USER_ID, slot)
    body["title"] = "Intro call: %s %s" % (lead.first, lead.last)
    body["toNotify"] = True
    t = now()
    st, made = c.request("POST", "/calendars/events/appointments", body)
    must(st, made, "appointment")
    lead.appointment_id = made.get("id") or (made.get("event") or {}).get("id")
    lead.stop = {"kind": "booking", "at": iso(t), "email": lead.email}
    lead.log("appointment %s booked on calendar Discovery call (API demo) for %s (toNotify true)" % (lead.appointment_id, slot))


def opt_out_dnd(c, lead):
    t = now()
    st, body = c.request("PUT", "/contacts/%s" % lead.id, {"dnd": True})
    must(st, body, "dnd")
    lead.stop = {"kind": "dnd", "at": iso(t), "email": lead.email}
    lead.log("contact switched to Do Not Disturb (dnd true)")


def opt_out_tag(c, lead):
    t = now()
    st, body = c.request("POST", "/contacts/%s/tags" % lead.id, {"tags": ["do-not-contact"]})
    must(st, body, "opt-out tag")
    lead.stop = {"kind": "tag", "at": iso(t), "email": lead.email}
    lead.log("tag do-not-contact added")


def resubmit(c, lead, how):
    submit(c, lead, how)


def stage_names(c):
    st, body = c.request("GET", "/opportunities/pipelines?locationId=%s" % LOC)
    out = {}
    for p in body.get("pipelines") or []:
        for s in p.get("stages") or []:
            out[s["id"]] = s["name"]
    return out


def collect(c, scenario, leads, stages, started, notes, not_run, expect, measured):
    run = {"scenario": scenario, "ran_at": iso(started), "location_id": LOC, "pipeline": PIPELINE_ID,
           "wait_seconds": WAIT_SECONDS, "measured_wait_seconds": measured, "read_back_at": None, "contacts": [], "stop": None, "opportunities": [],
           "tasks": [], "messages": [], "expect": expect, "events": [], "notes": notes, "not_run": not_run}
    for lead in leads:
        if lead.stop:
            run["stop"] = lead.stop
    run["read_back_at"] = iso(now())
    for lead in leads:
        st, body = c.request("GET", "/contacts/%s" % lead.id)
        ct = body["contact"]
        run["contacts"].append({"email": lead.email, "id": lead.id, "dnd": ct.get("dnd"), "tags": sorted(ct.get("tags") or [])})
        for o in lf.read_opportunities(c, LOC, lead.id, lead.email):
            o["pipeline"] = o.pop("pipeline_id")
            o["stage"] = stages.get(o.pop("stage_id"), "?")
            run["opportunities"].append(o)
        run["tasks"].extend(lf.read_tasks(c, lead.id, lead.email))
        run["messages"].extend(messages(c, lead))
        run["events"].extend(lead.events)
    run["events"].sort(key=lambda e: e["at"])
    return run


def save(run):
    OUT.mkdir(parents=True, exist_ok=True)
    stem = "%s-lead-follow-up-%s" % (DAY, run["scenario"])
    (OUT / (stem + ".json")).write_text(json.dumps(run, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    (OUT / (stem + ".txt")).write_text(lf.render_text(run), encoding="utf-8")
    return stem


COMMON_NOT_RUN = [
    "The published form was not submitted by the script: it ends in a Cloudflare 'Verify you are human' check, which a script must not click. The runs start the same steps through the contact tag trigger.",
    "No real email or text left the sandbox: email sending is blocked for sandbox agencies, so each follow-up shows as failed in the message log.",
    "The reply is a message posted to the conversations API, not a mail from a mail server. No phone system, no call was made.",
    "The reminder wait was %d seconds in this copy of the workflow (the shipped value is 2 days)." % WAIT_SECONDS,
]


def main():
    c = g.Client(need_token())
    stages = stage_names(c)
    started = now()
    stamp = started.strftime("%H%M")
    a = Lead("normal", "Ava", "Normal" + stamp)
    b = Lead("duplicate", "Ben", "Twice" + stamp)
    r = Lead("reply", "Cara", "Replies" + stamp)
    k = Lead("booked", "Dev", "Booked" + stamp)
    d = Lead("optout-dnd", "Eve", "Dnd" + stamp)
    t = Lead("optout-tag", "Finn", "Tagged" + stamp)
    leads = [a, b, r, k, d, t]
    # a second contact for the duplicate run is not wanted: the same email goes in three times
    for lead in leads:
        start(c, lead)
    # wait for every first follow-up message, so the stops land inside the reminder wait
    for lead in leads:
        lead.welcome_seen = wait_for(c, lead, lambda lead=lead: welcome_at(c, lead), 90, "the follow-up email of " + lead.email)
        lead.log("follow-up email read back at %s" % lead.welcome_seen)
    # the second form submit of the same email, while the first is still waiting
    resubmit(c, b, "again, while the first is still in the reminder wait")
    reply(c, r)
    book(c, k)
    opt_out_dnd(c, d)
    opt_out_tag(c, t)
    # the reminder wait runs longer than its setting when six leads are in it at once, so the runs wait for
    # the control leads' reminders by reading the message log, never by a fixed time
    for lead in (a, b):
        lead.reminder_seen = wait_for(c, lead, lambda lead=lead: reminder_at(c, lead), 600, "the reminder of " + lead.email)
        gap = (lf.parse_time(lead.reminder_seen) - lf.parse_time(lead.welcome_seen)).total_seconds() if lead.reminder_seen else None
        lead.log("reminder read back at %s, %s seconds after the follow-up email (the wait step is set to %d)" % (lead.reminder_seen, int(gap) if gap else "?", WAIT_SECONDS))
    # the third submit comes after the reminder has gone, so the "already started" check is what answers it
    resubmit(c, b, "a third time, after the reminder")
    ready = now() + timedelta(seconds=60)
    while now() < ready:
        time.sleep(4)
    # the wait as the control lead measured it, which the stopped leads' zero is judged against
    measured = int((lf.parse_time(a.reminder_seen) - lf.parse_time(a.welcome_seen)).total_seconds())
    saved = []
    specs = [
        (a, "A normal lead: one opportunity, one task, one follow-up email, then one reminder after the wait.",
         {"*": {"opportunities": 1, "tasks": 1, "welcome": 1, "reminders": 1}}),
        (b, "The same email submits three times (the second while the first waits, the third after the reminder): still one contact, one opportunity, one task, one follow-up and one reminder.",
         {"*": {"opportunities": 1, "tasks": 1, "welcome": 1, "reminders": 1}}),
        (r, "A lead replies during the wait: no reminder follows.", {"*": {"opportunities": 1, "tasks": 1, "welcome": 1, "reminders": 0}}),
        (k, "A lead books a call during the wait: no reminder follows.", {"*": {"opportunities": 1, "tasks": 1, "welcome": 1, "reminders": 0}}),
        (d, "A lead is switched to Do Not Disturb during the wait: no reminder follows.", {"*": {"opportunities": 1, "tasks": 1, "welcome": 1, "reminders": 0}}),
        (t, "A lead is tagged do-not-contact during the wait: no reminder follows.", {"*": {"opportunities": 1, "tasks": 1, "welcome": 1, "reminders": 0}}),
    ]
    for lead, note, expect in specs:
        run = collect(c, lead.scenario, [lead], stages, started, [note], COMMON_NOT_RUN, expect, measured)
        problems = lf.check_run(run)
        stem = save(run)
        saved.append(stem)
        print("%-12s %s" % (lead.scenario, "PASS" if not problems else "FAIL " + "; ".join(problems)))
    if k.appointment_id:
        st, body = c.request("DELETE", "/calendars/events/%s" % k.appointment_id)
        print("cleanup: appointment %s deleted (HTTP %s)" % (k.appointment_id, st))
    print("saved:", ", ".join(saved))


if __name__ == "__main__":
    main()
