"""A HighLevel Voice AI receptionist for a made-up HVAC business, built through the API
(docs/voice-ai-hvac-receptionist.md): request building, a lint of the prompt, response checks and
the idempotent run. Nothing in this file touches the network by itself. The live run in
tests/voice_ai_hvac_receptionist.py and the offline test in tests/ghl_voice_ai.test.py both drive it,
the first against the HighLevel sandbox and the second against a stand-in server written from the
vendor's Voice AI API schema and from the answers the sandbox gave on 2026-12-05.

It builds the same pieces a real inbound HVAC line needs: the agent with its prompt and welcome line,
a booking calendar, three contact fields for what the caller says, a booking action, a transfer to a
person, and one data extraction action per field. No call is placed: the sandbox has no phone number.
"""
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ghl_setup as g  # noqa: E402

AGENT_NAME = "HVAC Receptionist (API demo)"
BUSINESS_NAME = "Northline Heating and Air"
CALENDAR_NAME = "HVAC service visit (API demo)"
TIMEZONE = "America/Chicago"
# The vendor page gives no upper bound, the sandbox refused 4, 5 and 7 days with "Invalid actionParameters"
# and took 3 (measured 2026-12-05), so the booking action offers three days ahead.
OFFER_DAYS = 3
TRANSFER_NUMBER = "+15125550143"      # a 555 number: nothing rings
NOTIFY_EMAIL = "dispatch@northline-demo.example"
WELCOME = "Thanks for calling Northline Heating and Air. This is the automated assistant. What can I help you with today?"

# The made-up business serves these ZIP codes and no others. The prompt carries them and the lint
# below checks the prompt against this list in both directions.
SERVICE_ZIPS = [
    "78701", "78702", "78703", "78704", "78705", "78721", "78722", "78723", "78741", "78744",
    "78745", "78746", "78748", "78749", "78751", "78752", "78753", "78756", "78757", "78758",
]

FIELDS = {
    "zip": ("Caller ZIP code", "The ZIP code the caller gave for the service address"),
    "service": ("Requested HVAC service", "What the caller needs: repair, maintenance, installation quote or emergency"),
    "callback": ("Callback window", "When the caller wants a person to ring back, in their own words"),
}

EXTRACTIONS = {
    "zip": ("Save caller ZIP code", "The five digit ZIP code of the address where service is needed.",
            ["78704", "78758"]),
    "service": ("Save requested service", "What the caller needs done: repair, maintenance, installation quote or emergency.",
                ["air conditioner not cooling", "yearly furnace check"]),
    "callback": ("Save callback window", "When the caller would like a person to call them back, as they said it.",
                 ["tomorrow morning", "after 4 pm today"]),
}

PROMPT_SECTIONS = ("ROLE", "FLOW", "EMERGENCIES", "SERVICE AREA", "BOOKING", "HANDING OVER TO A PERSON",
                   "WHEN THE TRANSFER DOES NOT CONNECT", "NEVER")


def agent_prompt(zips=None):
    zips = SERVICE_ZIPS if zips is None else zips
    return """ROLE
You answer the phone for %(biz)s, a heating and air company. You are an automated assistant and you say so if asked. You are friendly, brief and calm. One question at a time. You speak in plain sentences and never read out lists.

FLOW
1. Ask what is going on: a repair, a yearly check, a quote for a new system, or an emergency.
2. Ask for the ZIP code of the address where the work is needed and check it against SERVICE AREA below.
3. Take the caller's full name and the best phone number. Read the number back digit by digit and wait for a yes.
4. Take the street address of the job.
5. Offer a visit using BOOKING below, or take a callback request.
6. Finish with one sentence that repeats the day and time, or the callback window, and thank them.

EMERGENCIES
If the caller smells gas, hears hissing, sees smoke or says anyone feels unwell from fumes: tell them to leave the building and call 911 and the gas company first, then say you are putting a person on the line, and use the transfer action at once. Do not ask the ZIP code first. No heat in freezing weather or no cooling for a person who is elderly or ill is urgent: book the earliest slot and also use the transfer action.

SERVICE AREA
We serve only these ZIP codes: %(zips)s.
If the ZIP code is on the list, carry on. If it is not on the list, say we do not cover that area yet, do not book, offer to save a callback request so a person can suggest a company nearby, and save the ZIP code. Never guess whether a ZIP code is covered: if you did not catch all five digits, ask again.

BOOKING
Use the booking action to offer up to three open times. A visit is booked only after you have the name, a confirmed phone number, the street address and an open time the caller chose. If the calendar has no open time, say so, do not promise anything, and take a callback request instead: ask when they would like the call and save it as the callback window.

HANDING OVER TO A PERSON
Use the transfer action when the caller asks for a person, is upset, asks for a price, a warranty or a refund, asks about gas or electrical work, or asks for anything outside this list. Say one short sentence first: you are connecting them to the team.

WHEN THE TRANSFER DOES NOT CONNECT
If nobody picks up or the call drops back to you, apologise once, say a person will call back within one business hour, ask what time suits them and save it as the callback window. Do not try the transfer a second time. Do not leave the caller without a next step.

NEVER
Never quote a price, a discount or an arrival time. Never diagnose a fault or advise on repairs, gas or wiring. Never say a visit is booked until the booking action has confirmed it. Never invent a ZIP code, a policy or a service. If you are unsure, hand over to a person.
""" % {"biz": BUSINESS_NAME, "zips": ", ".join(zips)}


def lint_prompt(prompt, zips=None):
    """The checks a stranger can run on the prompt without a call: every section is there, every
    ZIP code in the list is in the prompt, no other five digit number is, and the rules that keep a
    voice agent safe are written down."""
    zips = SERVICE_ZIPS if zips is None else zips
    problems = []
    for sec in PROMPT_SECTIONS:
        if not re.search(r"^%s$" % re.escape(sec), prompt, re.M):
            problems.append("section %s is missing" % sec)
    present = set(re.findall(r"\b\d{5}\b", prompt))
    for z in zips:
        if z not in present:
            problems.append("service ZIP %s is not in the prompt" % z)
    for z in sorted(present - set(zips)):
        problems.append("the prompt names ZIP %s, which is not a service ZIP" % z)
    if len(prompt) > 8000:
        problems.append("the prompt is %d characters, over the 8000 this build allows" % len(prompt))
    for phrase in ("do not book", "Never quote a price", "Do not try the transfer a second time",
                   "Read the number back", "leave the building and call 911"):
        if phrase.lower() not in prompt.lower():
            problems.append("the rule %r is missing" % phrase)
    return problems


# ---------------------------------------------------------------- request building

def field_def_body(name, placeholder):
    return {"name": name, "dataType": "TEXT", "model": "contact", "placeholder": placeholder}


def calendar_body(location_id, user_id):
    body = g.calendar_body(location_id, user_id, CALENDAR_NAME)
    body["description"] = "One hour heating and air service visit, weekdays 8 to 5. Made by the API for the receptionist demo."
    body["slotDuration"] = 60
    body["slotInterval"] = 60
    body["openHours"] = [{"daysOfTheWeek": [d], "hours": [{"openHour": 8, "openMinute": 0,
                                                           "closeHour": 17, "closeMinute": 0}]}
                         for d in (1, 2, 3, 4, 5)]
    return body


def agent_body(location_id):
    return {
        "locationId": location_id,
        "agentName": AGENT_NAME,
        "businessName": BUSINESS_NAME,
        "welcomeMessage": WELCOME,
        "agentPrompt": agent_prompt(),
        "language": "en-US",
        "patienceLevel": "high",
        "maxCallDuration": 600,
        "sendUserIdleReminders": True,
        "reminderAfterIdleTimeSeconds": 8,
        "timezone": TIMEZONE,
        "sendPostCallNotificationTo": {"admins": True, "allUsers": False, "contactAssignedUser": False,
                                       "specificUsers": [], "customEmails": [NOTIFY_EMAIL]},
    }


def action_bodies(agent_id, location_id, calendar_id, field_ids):
    """One body per action, in the order the agent should offer them."""
    out = [
        {"agentId": agent_id, "locationId": location_id, "actionType": "APPOINTMENT_BOOKING",
         "name": "Book a service visit",
         "actionParameters": {"calendarId": calendar_id, "daysOfOfferingDates": OFFER_DAYS,
                              "slotsPerDay": 3, "hoursBetweenSlots": 2}},
        {"agentId": agent_id, "locationId": location_id, "actionType": "CALL_TRANSFER",
         "name": "Hand over to the on-call person",
         "actionParameters": {"triggerPrompt": "The caller asks for a person, reports an emergency, asks for a price, "
                                               "a warranty or a refund, or asks for anything this agent may not do.",
                              "transferToType": "number", "transferToValue": TRANSFER_NUMBER,
                              "triggerMessage": "One moment, I am connecting you to the team.",
                              "hearWhisperMessage": True}},
    ]
    for key, (name, description, examples) in EXTRACTIONS.items():
        out.append({"agentId": agent_id, "locationId": location_id, "actionType": "IN_CALL_DATA_EXTRACTION",
                    "name": name,
                    "actionParameters": {"contactFieldId": field_ids[key], "description": description,
                                         "examples": examples, "overwriteExistingValue": True}})
    return out


# ---------------------------------------------------------------- response checking

def check_field(obj, name, location_id):
    return g.check_field(obj, name, location_id)


def check_calendar(obj, location_id, user_id):
    if not obj or obj.get("name") != CALENDAR_NAME:
        raise g.CheckFailed("calendar %r not found in the answer" % CALENDAR_NAME)
    if obj.get("locationId") != location_id:
        raise g.CheckFailed("calendar belongs to location %r" % obj.get("locationId"))
    if obj.get("slotDuration") != 60:
        raise g.CheckFailed("calendar slotDuration is %r, wanted 60" % obj.get("slotDuration"))
    days = sorted(d for h in obj.get("openHours", []) for d in h.get("daysOfTheWeek", []))
    if days != [1, 2, 3, 4, 5]:
        raise g.CheckFailed("calendar open days are %r, wanted weekdays 1 to 5" % days)
    if user_id not in [m.get("userId") for m in obj.get("teamMembers", [])]:
        raise g.CheckFailed("calendar team members do not include the user")
    return obj


def check_agent(obj, location_id):
    if not obj or obj.get("agentName") != AGENT_NAME:
        raise g.CheckFailed("agent %r not found in the answer" % AGENT_NAME)
    if obj.get("locationId") != location_id:
        raise g.CheckFailed("agent belongs to location %r" % obj.get("locationId"))
    if obj.get("businessName") != BUSINESS_NAME:
        raise g.CheckFailed("agent business name is %r" % obj.get("businessName"))
    if obj.get("welcomeMessage") != WELCOME:
        raise g.CheckFailed("agent welcome message reads %r" % obj.get("welcomeMessage"))
    if obj.get("agentPrompt") != agent_prompt():
        raise g.CheckFailed("the stored agent prompt differs from the one that was sent")
    if obj.get("timezone") != TIMEZONE:
        raise g.CheckFailed("agent timezone is %r" % obj.get("timezone"))
    if obj.get("maxCallDuration") != 600:
        raise g.CheckFailed("agent maxCallDuration is %r" % obj.get("maxCallDuration"))
    if obj.get("inboundNumber"):
        raise g.CheckFailed("the agent has a phone number %r, this demo has none" % obj.get("inboundNumber"))
    if NOTIFY_EMAIL not in (obj.get("sendPostCallNotificationTo") or {}).get("customEmails", []):
        raise g.CheckFailed("the post call notification does not reach %s" % NOTIFY_EMAIL)
    return obj


def check_actions(agent_obj, calendar_id, field_ids):
    """The agent must carry exactly the actions that were asked for, each with its parameters."""
    acts = agent_obj.get("actions") or []
    by_name = {a.get("name"): a for a in acts}
    if len(by_name) != len(acts):
        raise g.CheckFailed("two actions on the agent share a name")
    want = {"Book a service visit": "APPOINTMENT_BOOKING", "Hand over to the on-call person": "CALL_TRANSFER"}
    want.update({v[0]: "IN_CALL_DATA_EXTRACTION" for v in EXTRACTIONS.values()})
    if set(by_name) != set(want):
        raise g.CheckFailed("agent actions are %r, wanted %r" % (sorted(by_name), sorted(want)))
    for name, kind in want.items():
        a = by_name[name]
        if a.get("actionType") != kind:
            raise g.CheckFailed("action %r is %r, wanted %r" % (name, a.get("actionType"), kind))
    p = by_name["Book a service visit"].get("actionParameters") or {}
    if p.get("calendarId") != calendar_id:
        raise g.CheckFailed("the booking action points at calendar %r" % p.get("calendarId"))
    t = by_name["Hand over to the on-call person"].get("actionParameters") or {}
    if t.get("transferToValue") != TRANSFER_NUMBER or t.get("transferToType") != "number":
        raise g.CheckFailed("the transfer action goes to %r" % t.get("transferToValue"))
    for key, (name, _d, _e) in EXTRACTIONS.items():
        e = by_name[name].get("actionParameters") or {}
        if e.get("contactFieldId") != field_ids[key]:
            raise g.CheckFailed("extraction %r writes to field %r" % (name, e.get("contactFieldId")))
    return by_name


# ---------------------------------------------------------------- the run

def _agents(c, loc):
    st, body = c.request("GET", "/voice-ai/agents?locationId=%s&page=1&pageSize=50" % loc)
    return g.expect(st, body, (200,), "list voice agents").get("agents", [])


def run_fields(c, loc, log):
    st, body = c.request("GET", "/locations/%s/customFields?model=contact" % loc)
    existing = g.expect(st, body, (200,), "list custom fields").get("customFields", [])
    ids = {}
    for key, (name, placeholder) in FIELDS.items():
        hit = g.find_by_name(existing, name)
        if hit:
            log("field already exists: %s (%s)" % (name, hit["id"]))
        else:
            st, body = c.request("POST", "/locations/%s/customFields" % loc, field_def_body(name, placeholder))
            hit = g.expect(st, body, (200, 201), "create field %s" % name).get("customField")
            log("field created: %s (%s)" % (name, hit["id"]))
        check_field(hit, name, loc)
        ids[key] = hit["id"]
    return ids


def run_calendar(c, loc, user_id, log):
    st, body = c.request("GET", "/calendars/?locationId=%s" % loc)
    cals = g.expect(st, body, (200,), "list calendars").get("calendars", [])
    hit = g.find_by_name(cals, CALENDAR_NAME)
    if hit:
        log("calendar already exists: %s" % hit["id"])
    else:
        st, body = c.request("POST", "/calendars/", calendar_body(loc, user_id))
        hit = g.expect(st, body, (200, 201), "create calendar").get("calendar") or {}
        log("calendar created: %s" % hit.get("id"))
    st, body = c.request("GET", "/calendars/%s" % hit["id"])
    back = g.expect(st, body, (200,), "read the calendar back").get("calendar") or {}
    check_calendar(back, loc, user_id)
    return back["id"]


def run_agent(c, loc, calendar_id, field_ids, log):
    found = [a for a in _agents(c, loc) if a.get("agentName") == AGENT_NAME]
    if len(found) > 1:
        raise g.CheckFailed("%d agents are named %r, cannot pick one" % (len(found), AGENT_NAME))
    if found:
        agent_id = found[0]["id"]
        patch = agent_body(loc)
        patch.pop("locationId")
        st, body = c.request("PATCH", "/voice-ai/agents/%s?locationId=%s" % (agent_id, loc), patch)
        g.expect(st, body, (200, 201), "update the agent")
        log("agent already exists, settings sent again: %s" % agent_id)
        created = False
    else:
        st, body = c.request("POST", "/voice-ai/agents", agent_body(loc))
        agent_id = g.expect(st, body, (200, 201), "create the agent").get("id")
        if not agent_id:
            raise g.CheckFailed("the agent answer carries no id")
        log("agent created: %s" % agent_id)
        created = True

    st, body = c.request("GET", "/voice-ai/agents/%s?locationId=%s" % (agent_id, loc))
    current = g.expect(st, body, (200,), "read the agent").get("actions") or []
    have = {a.get("name"): a for a in current}
    for want in action_bodies(agent_id, loc, calendar_id, field_ids):
        old = have.get(want["name"])
        if old:
            body_put = {k: want[k] for k in ("agentId", "locationId", "actionType", "name", "actionParameters")}
            st, body = c.request("PUT", "/voice-ai/actions/%s" % old["id"], body_put)
            g.expect(st, body, (200, 201), "update action %s" % want["name"])
            log("action updated: %s" % want["name"])
        else:
            st, body = c.request("POST", "/voice-ai/actions", want)
            g.expect(st, body, (200, 201), "create action %s" % want["name"])
            log("action created: %s" % want["name"])

    st, body = c.request("GET", "/voice-ai/agents/%s?locationId=%s" % (agent_id, loc))
    back = g.expect(st, body, (200,), "read the agent back")
    check_agent(back, loc)
    actions = check_actions(back, calendar_id, field_ids)
    log("agent read back: %d actions, prompt %d characters, no phone number" % (len(actions), len(back["agentPrompt"])))
    return {"agentId": agent_id, "created": created, "actions": sorted(actions), "promptChars": len(back["agentPrompt"])}


def run_all(c, loc, user_id, log=print):
    problems = lint_prompt(agent_prompt())
    if problems:
        raise g.CheckFailed("the prompt fails its own lint: %s" % "; ".join(problems))
    field_ids = run_fields(c, loc, log)
    calendar_id = run_calendar(c, loc, user_id, log)
    result = run_agent(c, loc, calendar_id, field_ids, log)
    result.update({"calendarId": calendar_id, "fieldIds": field_ids})
    # the call log is empty until a call is placed; reading it proves the scope and shows the sandbox has none
    st, body = c.request("GET", "/voice-ai/dashboard/call-logs?locationId=%s&agentId=%s" % (loc, result["agentId"]))
    logs = g.expect(st, body, (200,), "read the call log")
    result["callLogs"] = logs.get("totalRecords", len(logs.get("callLogs", [])))
    log("call log read: %s call(s)" % result["callLogs"])
    return result
