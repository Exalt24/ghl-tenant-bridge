# LIFESPAN: permanent
"""Lead follow-up in HighLevel (docs/lead-followup.md): the read back of one lead and the checks over a saved run.

Nothing in this file touches the network by itself. tests/lead_followup_live.py reads the sandbox through it and
saves one run file per scenario; tests/ghl_lead_followup.test.py reads those saved runs and doctored copies of them.

A run is a plain dict (saved as JSON):

  scenario, ran_at, location_id, pipeline, wait_seconds, measured_wait_seconds, read_back_at
  contacts       [{email, id, dnd, tags}]
  stop           None, or {kind: reply|booking|dnd|tag, at, email}
  opportunities  [{id, name, status, stage, pipeline, email, created_at}]
  tasks          [{id, title, assigned_to, completed, email, created_at}]
  messages       [{email, direction, role, status, subject, at}]    role: welcome | reminder | inbound | other
  expect         {opportunities, tasks, welcome, reminders}        per contact email

The rules the checks enforce are the ones the job asked for: one opportunity per lead, one task per lead, one
follow-up message, and no reminder after the lead replied, booked a call or opted out.
"""
from datetime import datetime, timedelta, timezone

WELCOME_MARK = "thanks for getting in touch"
REMINDER_MARK = "checking in"
FIRST_TASK_MARK = "call new lead"
# the reminder has this long, after the welcome email, to fire before a zero is trusted
READ_BACK_MARGIN_SECONDS = 90
# when the same run measured the wait on a control lead, a shorter margin is enough
MEASURED_MARGIN_SECONDS = 30


def parse_time(text):
    return datetime.fromisoformat(str(text).replace("Z", "+00:00"))


def classify_message(subject, body="", direction="outbound"):
    if direction == "inbound":
        return "inbound"
    text = ("%s %s" % (subject or "", body or "")).lower()
    if REMINDER_MARK in text:
        return "reminder"
    if WELCOME_MARK in text:
        return "welcome"
    return "other"


# ---------------------------------------------------------------- read back from the API

def read_contact(c, loc, email):
    """The contact for an email through the duplicate-aware search. Returns None when there is none."""
    import urllib.parse
    st, body = c.request("GET", "/contacts/?locationId=%s&query=%s&limit=20" % (loc, urllib.parse.quote(email)))
    found = [x for x in (body.get("contacts") or []) if (x.get("email") or "").lower() == email.lower()]
    return found[0] if found else None


def read_opportunities(c, loc, contact_id, email):
    st, body = c.request("GET", "/opportunities/search?location_id=%s&contact_id=%s&limit=50" % (loc, contact_id))
    out = []
    for o in body.get("opportunities") or []:
        out.append({"id": o["id"], "name": o.get("name"), "status": o.get("status"),
                    "stage_id": o.get("pipelineStageId"), "pipeline_id": o.get("pipelineId"),
                    "email": email, "created_at": o.get("createdAt")})
    return out


def read_tasks(c, contact_id, email):
    st, body = c.request("GET", "/contacts/%s/tasks" % contact_id)
    return [{"id": t["id"], "title": t.get("title"), "assigned_to": t.get("assignedTo"),
             "completed": bool(t.get("completed")), "email": email, "created_at": t.get("dateAdded")}
            for t in (body.get("tasks") or [])]


def read_messages(c, loc, contact_id, email):
    st, body = c.request("GET", "/conversations/search?locationId=%s&contactId=%s" % (loc, contact_id))
    out = []
    for conv in body.get("conversations") or []:
        st, mb = c.request("GET", "/conversations/%s/messages?limit=100" % conv["id"])
        inner = mb.get("messages") or {}
        rows = inner.get("messages") if isinstance(inner, dict) else inner
        for m in rows or []:
            direction = m.get("direction") or "outbound"
            subject = (m.get("meta") or {}).get("email", {}).get("subject") or m.get("subject") or ""
            out.append({"email": email, "direction": direction, "type": m.get("messageType") or m.get("type"),
                        "status": m.get("status"), "subject": subject, "body": (m.get("body") or "").split("If you no")[0].replace("\n", " ")[:160],
                        "role": classify_message(subject, m.get("body"), direction),
                        "at": m.get("dateAdded")})
    return sorted(out, key=lambda m: m["at"] or "")


# ---------------------------------------------------------------- checks over a saved run

def check_run(run):
    """Every problem found in a saved run, as plain sentences. An empty list means the run holds up."""
    problems = []
    expect = run.get("expect") or {}
    emails = [c["email"].lower() for c in run.get("contacts", [])]
    if not emails:
        return ["the run has no contacts"]
    if len(set(emails)) != len(emails):
        problems.append("two contacts share an email: the form submit made a duplicate contact")
    pipeline = run.get("pipeline")
    stop = run.get("stop")
    for email in emails:
        opps = [o for o in run.get("opportunities", []) if o["email"].lower() == email and o.get("pipeline") == pipeline]
        tasks = [t for t in run.get("tasks", []) if t["email"].lower() == email
                 and FIRST_TASK_MARK in (t.get("title") or "").lower()]
        msgs = [m for m in run.get("messages", []) if m["email"].lower() == email]
        welcome = [m for m in msgs if m["role"] == "welcome"]
        reminders = [m for m in msgs if m["role"] == "reminder"]
        want = expect.get(email) or expect.get("*") or {}
        if len(opps) != want.get("opportunities", 1):
            problems.append("%s: %d opportunities in %s, expected %d" % (email, len(opps), pipeline, want.get("opportunities", 1)))
        if len(tasks) != want.get("tasks", 1):
            problems.append("%s: %d first-contact tasks, expected %d" % (email, len(tasks), want.get("tasks", 1)))
        if len(welcome) != want.get("welcome", 1):
            problems.append("%s: %d follow-up messages, expected %d" % (email, len(welcome), want.get("welcome", 1)))
        stopped_here = bool(stop) and stop.get("email", "").lower() == email
        if stopped_here:
            at = parse_time(stop["at"])
            late = [m for m in reminders if parse_time(m["at"]) > at]
            if late:
                problems.append("%s: %d reminder(s) went out after the %s stop" % (email, len(late), stop["kind"]))
            if reminders and want.get("reminders", 0) == 0:
                problems.append("%s: %d reminder(s) exist for a lead that stopped, expected 0" % (email, len(reminders)))
            # a zero only counts when the reminder had time to fire: the wait the control lead measured in the
            # same run when there is one, else the wait that was set, plus a margin
            first = min((parse_time(m["at"]) for m in welcome), default=None)
            seen = run.get("read_back_at")
            measured = run.get("measured_wait_seconds")
            need = (measured + MEASURED_MARGIN_SECONDS) if measured else (run.get("wait_seconds", 0) + READ_BACK_MARGIN_SECONDS)
            if first and seen and parse_time(seen) < first + timedelta(seconds=need):
                problems.append("%s: read back %s seconds after the welcome email, before the reminder wait could have ended (%s needed)"
                                % (email, int((parse_time(seen) - first).total_seconds()), need))
        else:
            if len(reminders) != want.get("reminders", 1):
                problems.append("%s: %d reminders, expected %d (the control must show the reminder does fire)"
                                % (email, len(reminders), want.get("reminders", 1)))
    return problems


def render_text(run):
    """The saved run as a plain text page, for people. The JSON next to it is what the test reads."""
    out = ["Lead follow-up run: %s" % run["scenario"],
           "Read back at %s in the HighLevel developer sandbox, location %s, pipeline %s." % (run.get("read_back_at"), run.get("location_id"), run.get("pipeline")),
           "Reminder wait in the workflow: %s seconds." % run.get("wait_seconds"), ""]
    for note in run.get("notes", []):
        out.append(note)
    out.append("")
    for ev in run.get("events", []):
        out.append("%s  %s" % (ev["at"], ev["what"]))
    out.append("")
    out.append("Contacts:")
    for c in run.get("contacts", []):
        out.append("  %s  id=%s  dnd=%s  tags=%s" % (c["email"], c["id"], c.get("dnd"), ",".join(c.get("tags") or [])))
    out.append("Opportunities (%d):" % len(run.get("opportunities", [])))
    for o in run.get("opportunities", []):
        out.append("  %s  %s  stage=%s  status=%s  created=%s" % (o["email"], o["name"], o.get("stage"), o["status"], o["created_at"]))
    out.append("Tasks (%d):" % len(run.get("tasks", [])))
    for t in run.get("tasks", []):
        out.append("  %s  %s  assigned=%s  completed=%s" % (t["email"], t["title"], t["assigned_to"], t["completed"]))
    out.append("Messages (%d):" % len(run.get("messages", [])))
    for m in run.get("messages", []):
        out.append("  %s  %s  %s  %s  %s  %s" % (m["at"], m["email"], m["direction"], m["role"], m["status"], m["subject"]))
    out.append("")
    stop = run.get("stop")
    out.append("Stop: %s" % ("none" if not stop else "%s at %s for %s" % (stop["kind"], stop["at"], stop["email"])))
    problems = check_run(run)
    out.append("Checks: %s" % ("PASS" if not problems else "FAIL"))
    out.extend("  " + p for p in problems)
    for lim in run.get("not_run", []):
        out.append("Not run: " + lim)
    return "\n".join(out) + "\n"
