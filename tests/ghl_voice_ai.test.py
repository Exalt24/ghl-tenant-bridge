"""Offline test for tests/ghl_voice_ai.py: the prompt lint, the request bodies, the response checks and
the whole receptionist build, run against a stand-in HighLevel server on 127.0.0.1. CI runs it with no
token and no network.

The stand-in is written from the vendor's Voice AI API page and from what the sandbox answered on
2026-12-05 (shapes only, ids invented). It refuses what the real API refused: no token, a booking action
that offers more than three days ahead, a second booking action for the same calendar, a transfer
number without a plus sign, a data extraction with no examples or one that points at no field.

GHL_VOICE_PATH points the test at a mutated copy of ghl_voice_ai.py (tests/ghl_voice_ai_mutants.py).
"""
import importlib.util
import json
import os
import re
import sys
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import ghl_setup as g  # noqa: E402

MODULE = os.environ.get("GHL_VOICE_PATH") or str(HERE / "ghl_voice_ai.py")
spec = importlib.util.spec_from_file_location("ghl_voice_ai_under_test", MODULE)
v = importlib.util.module_from_spec(spec)
spec.loader.exec_module(v)

LOC = "LOC000000000000000001"
USER = "USER00000000000000001"
TOKEN = "stand-in-token-not-a-secret"
passed = failed = 0


def check(name, cond, detail=""):
    global passed, failed
    if cond:
        passed += 1
    else:
        failed += 1
        print("FAIL  %s %s" % (name, detail))


class State:
    def __init__(self):
        self.n = 0
        self.fields, self.calendars, self.agents, self.logs = [], [], [], []
        self.creates = []
        self.drop_notify = False       # the agent keeps no notification list (a silent loss)
        self.drop_actions = False      # actions are accepted and not kept
        self.refuse_prefix = None
        self.mangle_agent = None       # a function that changes what a read of the agent returns
        self.mangle_calendar = None    # the same for a read of the calendar

    def new_id(self, kind):
        self.n += 1
        return "%s%018d" % (kind, self.n)


def bad(msg="Invalid actionParameters for the given actionType"):
    return 422, {"message": [msg], "error": "Unprocessable Entity", "statusCode": 422}


def valid_action(state, body, agent, skip_id=None):
    t, p = body.get("actionType"), body.get("actionParameters") or {}
    if not body.get("name"):
        return bad("name should not be empty")
    if t == "CALL_TRANSFER":
        if not re.fullmatch(r"\+\d{10,15}", p.get("transferToValue", "")) or p.get("transferToType") != "number" \
                or not p.get("triggerPrompt") or not p.get("triggerMessage"):
            return bad()
    elif t in ("DATA_EXTRACTION", "IN_CALL_DATA_EXTRACTION"):
        if not p.get("contactFieldId") or not p.get("description") or not (1 <= len(p.get("examples", [])) <= 5):
            return bad()
        if not any(f["id"] == p["contactFieldId"] for f in state.fields):
            return 400, {"message": "contact field not found"}
    elif t == "APPOINTMENT_BOOKING":
        d, s, h = (p.get(k) for k in ("daysOfOfferingDates", "slotsPerDay", "hoursBetweenSlots"))
        if not p.get("calendarId") or not all(isinstance(x, int) and x >= 1 for x in (d, s, h)) or d > 3:
            return bad()
        if not any(c["id"] == p["calendarId"] for c in state.calendars):
            return 400, {"message": "calendar not found"}
        if any(a["actionType"] == t and a["actionParameters"].get("calendarId") == p["calendarId"] and a["id"] != skip_id
               for a in agent["actions"]):
            return 400, {"message": "An action with the same calendar ID already exists"}
    else:
        return bad()
    return None


def make_handler(state):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def send(self, status, body=None):
            data = json.dumps(body).encode() if body is not None else b""
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def handle_any(self, method):
            url = urllib.parse.urlparse(self.path)
            path, q = url.path.rstrip("/"), urllib.parse.parse_qs(url.query)
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n)) if n else None
            if self.headers.get("Authorization") != "Bearer " + TOKEN:
                return self.send(401, {"message": "Unauthorized"})
            if not self.headers.get("Version"):
                return self.send(400, {"message": "Version header missing"})
            if state.refuse_prefix and path.startswith(state.refuse_prefix):
                return self.send(401, {"message": "The token is not authorized for this scope."})
            return self.route(method, path, q, body)

        def route(self, method, P, q, body):
            if P == "/users":
                return self.send(200, {"users": [{"id": USER}]})
            if re.fullmatch(r"/locations/[^/]+/customFields", P):
                if method == "GET":
                    return self.send(200, {"customFields": state.fields})
                f = {"id": state.new_id("F"), "model": body.get("model"), "name": body["name"],
                     "fieldKey": "contact." + re.sub(r"\W+", "_", body["name"].lower()),
                     "dataType": body["dataType"], "locationId": LOC}
                state.fields.append(f)
                state.creates.append(("field", body["name"]))
                return self.send(201, {"customField": f})
            if P == "/calendars":
                if method == "GET":
                    return self.send(200, {"calendars": state.calendars})
                cal = dict(body)
                cal["id"] = state.new_id("K")
                state.calendars.append(cal)
                state.creates.append(("calendar", body["name"]))
                return self.send(201, {"calendar": cal})
            m = re.fullmatch(r"/calendars/([^/]+)", P)
            if m and method == "GET":
                cal = next((x for x in state.calendars if x["id"] == m.group(1)), None)
                if cal and state.mangle_calendar:
                    cal = state.mangle_calendar(json.loads(json.dumps(cal)))
                return self.send(200, {"calendar": cal}) if cal else self.send(404, {"message": "not found"})
            if P == "/voice-ai/agents":
                if method == "GET":
                    return self.send(200, {"agents": [{"id": a["id"], "agentName": a["agentName"]} for a in state.agents],
                                           "total": len(state.agents)})
                if not (1 <= len(body.get("agentName", "")) <= 40) or not (1 <= len(body.get("welcomeMessage", "x")) <= 190):
                    return self.send(422, {"message": ["agentName or welcomeMessage out of range"]})
                if not (180 <= body.get("maxCallDuration", 300) <= 900):
                    return self.send(422, {"message": ["maxCallDuration must be 180 to 900"]})
                a = dict(body)
                a.update({"id": state.new_id("A"), "actions": [], "inboundNumber": None})
                if state.drop_notify:
                    a["sendPostCallNotificationTo"] = {"admins": True, "customEmails": []}
                state.agents.append(a)
                state.creates.append(("agent", body["agentName"]))
                return self.send(201, a)
            m = re.fullmatch(r"/voice-ai/agents/([^/]+)", P)
            if m:
                a = next((x for x in state.agents if x["id"] == m.group(1)), None)
                if a is None:
                    return self.send(404, {"message": "agent not found"})
                if method == "GET":
                    shown = json.loads(json.dumps(a))
                    return self.send(200, state.mangle_agent(shown) if state.mangle_agent else shown)
                if method == "PATCH":
                    if "locationId" in (body or {}):
                        return self.send(422, {"message": ["property locationId should not exist"]})
                    a.update({k: val for k, val in body.items() if k not in ("id", "actions", "locationId")})
                    return self.send(200, a)
            if P == "/voice-ai/actions" and method == "POST":
                a = next((x for x in state.agents if x["id"] == body.get("agentId")), None)
                if a is None:
                    return self.send(404, {"message": "agent not found"})
                err = valid_action(state, body, a)
                if err:
                    return self.send(*err)
                if any(x["name"] == body["name"] for x in a["actions"]):
                    return self.send(400, {"message": "An action with the same name already exists"})
                act = {"id": state.new_id("X"), "actionType": body["actionType"], "name": body["name"],
                       "actionParameters": body["actionParameters"]}
                if not state.drop_actions:
                    a["actions"].append(act)
                state.creates.append(("action", body["name"]))
                return self.send(201, act)
            m = re.fullmatch(r"/voice-ai/actions/([^/]+)", P)
            if m and method == "PUT":
                for a in state.agents:
                    for i, act in enumerate(a["actions"]):
                        if act["id"] == m.group(1):
                            err = valid_action(state, body, a, skip_id=act["id"])
                            if err:
                                return self.send(*err)
                            a["actions"][i] = {"id": act["id"], "actionType": body["actionType"], "name": body["name"],
                                               "actionParameters": body["actionParameters"]}
                            return self.send(200, a["actions"][i])
                return self.send(404, {"message": "action not found"})
            if P == "/voice-ai/dashboard/call-logs":
                return self.send(200, {"callLogs": state.logs, "totalRecords": len(state.logs)})
            return self.send(404, {"message": "no route " + P})

        def do_GET(self):
            self.handle_any("GET")

        def do_POST(self):
            self.handle_any("POST")

        def do_PUT(self):
            self.handle_any("PUT")

        def do_PATCH(self):
            self.handle_any("PATCH")

        def do_DELETE(self):
            self.handle_any("DELETE")

    return H


class Rig:
    def __init__(self, token=TOKEN):
        self.state = State()
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.state))
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.base = "http://127.0.0.1:%d" % self.httpd.server_address[1]
        self.client = g.Client(token, base=self.base, throttle=g.Throttle(lambda: 0.0, lambda s: None))
        self.client.throttle.wait = lambda: None

    def run(self):
        return v.run_all(self.client, LOC, USER, log=lambda *_: None)

    def close(self):
        self.httpd.shutdown()


# ---- the prompt lint ----------------------------------------------------------------------------
check("the shipped prompt passes its own lint", v.lint_prompt(v.agent_prompt()) == [], str(v.lint_prompt(v.agent_prompt())))
check("every service ZIP is five digits and unique", all(re.fullmatch(r"\d{5}", z) for z in v.SERVICE_ZIPS) and len(set(v.SERVICE_ZIPS)) == len(v.SERVICE_ZIPS))
check("the lint notices a dropped section", any("EMERGENCIES" in p for p in v.lint_prompt(v.agent_prompt().replace("\nEMERGENCIES\n", "\nSTORMS\n"))))
check("the lint notices a service ZIP missing from the prompt", any("78704" in p for p in v.lint_prompt(v.agent_prompt(v.SERVICE_ZIPS[:3]))))
check("the lint notices a ZIP in the prompt that is not served", any("90210" in p for p in v.lint_prompt(v.agent_prompt() + "\nWe also serve 90210.")))
check("the lint notices a dropped safety rule", any("Never quote a price" in p for p in v.lint_prompt(v.agent_prompt().replace("Never quote a price", "Quote a price"))))
check("the lint notices a missing failed transfer rule", any("transfer" in p.lower() for p in v.lint_prompt(v.agent_prompt().replace("Do not try the transfer a second time", ""))))
check("the lint notices an oversized prompt", any("characters" in p for p in v.lint_prompt(v.agent_prompt() + "x" * 8000)))

# ---- request bodies -------------------------------------------------------------------------------
body = v.agent_body(LOC)
check("the agent name fits the vendor's 1 to 40 characters", 1 <= len(body["agentName"]) <= 40)
check("the welcome line fits the vendor's 190 characters", len(body["welcomeMessage"]) <= 190)
check("the call length is inside the vendor's 180 to 900 seconds", 180 <= body["maxCallDuration"] <= 900)
check("the agent body carries no phone number", "inboundNumber" not in body)
check("the timezone is an IANA name", re.fullmatch(r"[A-Za-z_]+/[A-Za-z_]+", body["timezone"]) is not None)
acts = v.action_bodies("AG", LOC, "CAL", {"zip": "F1", "service": "F2", "callback": "F3"})
check("five actions are built: booking, transfer and three extractions", [a["actionType"] for a in acts] ==
      ["APPOINTMENT_BOOKING", "CALL_TRANSFER", "IN_CALL_DATA_EXTRACTION", "IN_CALL_DATA_EXTRACTION", "IN_CALL_DATA_EXTRACTION"])
check("the booking action offers at most three days ahead", acts[0]["actionParameters"]["daysOfOfferingDates"] <= 3)
check("the transfer number starts with a plus sign and is a 555 number", re.fullmatch(r"\+1\d{3}555\d{4}", acts[1]["actionParameters"]["transferToValue"]) is not None)
check("each extraction writes to a different field", len({a["actionParameters"]["contactFieldId"] for a in acts[2:]}) == 3)
check("every extraction has one to five examples", all(1 <= len(a["actionParameters"]["examples"]) <= 5 for a in acts[2:]))
check("every action name is unique", len({a["name"] for a in acts}) == 5)
cal = v.calendar_body(LOC, USER)
check("the calendar is open on weekdays only", sorted(d for h in cal["openHours"] for d in h["daysOfTheWeek"]) == [1, 2, 3, 4, 5])

# ---- the whole build, twice -------------------------------------------------------------------------
rig = Rig()
res = rig.run()
s = rig.state
check("first run creates 3 fields, 1 calendar, 1 agent and 5 actions", sorted(k for k, _ in s.creates) ==
      ["action"] * 5 + ["agent", "calendar"] + ["field"] * 3, str(s.creates))
check("the agent carries the five actions and no number", len(s.agents[0]["actions"]) == 5 and not s.agents[0]["inboundNumber"])
check("the booking action points at the calendar that was made", s.agents[0]["actions"][0]["actionParameters"]["calendarId"] == s.calendars[0]["id"])
check("the extractions point at the fields that were made", {a["actionParameters"]["contactFieldId"] for a in s.agents[0]["actions"][2:]} == {f["id"] for f in s.fields})
check("the call log is read and is empty", res["callLogs"] == 0)
n = len(s.creates)
res2 = rig.run()
check("a second run creates nothing new", len(s.creates) == n, str(s.creates[n:]))
check("a second run reports the agent as existing", res2["created"] is False and res["created"] is True)
check("a second run leaves one agent, one calendar, three fields", (len(s.agents), len(s.calendars), len(s.fields)) == (1, 1, 3))
check("a second run leaves five actions", len(s.agents[0]["actions"]) == 5)

# a changed setting on the agent is put back by the next run
s.agents[0]["welcomeMessage"] = "Hello from somewhere else"
s.agents[0]["agentPrompt"] = "You may quote prices."
rig.run()
check("a drifted welcome line and prompt are put back", s.agents[0]["welcomeMessage"] == v.WELCOME and s.agents[0]["agentPrompt"] == v.agent_prompt())
# a drifted action is put back too
s.agents[0]["actions"][1]["actionParameters"]["transferToValue"] = "+15125550199"
rig.run()
check("a drifted transfer number is put back", s.agents[0]["actions"][1]["actionParameters"]["transferToValue"] == v.TRANSFER_NUMBER)
# an agent of another name is left alone
s.agents.append({"id": "OTHER", "agentName": "Someone else's agent", "actions": [], "inboundNumber": None})
rig.run()
check("an agent we did not make is untouched", s.agents[1]["actions"] == [] and s.agents[1]["agentName"] == "Someone else's agent")
rig.close()

# ---- the read back catches what the API silently drops ---------------------------------------------
def fails(label, setup):
    r = Rig()
    setup(r.state)
    try:
        r.run()
        check(label, False)
    except g.CheckFailed:
        check(label, True)
    r.close()


fails("a notification list that was not kept fails the read back", lambda st: setattr(st, "drop_notify", True))
fails("actions that were accepted and not kept fail the read back", lambda st: setattr(st, "drop_actions", True))

r = Rig()
r.run()
r.state.agents[0]["inboundNumber"] = "+15125550100"
try:
    r.run()
    check("an agent that has gained a phone number fails the read back", False)
except g.CheckFailed:
    check("an agent that has gained a phone number fails the read back", True)
r.close()

r = Rig()
r.run()
r.state.agents[0]["actions"].append({"id": "EXTRA", "actionType": "SMS", "name": "Text everyone", "actionParameters": {}})
try:
    r.run()
    check("a stray extra action fails the read back", False)
except g.CheckFailed:
    check("a stray extra action fails the read back", True)
r.close()

r = Rig()
r.run()
r.state.agents.append({"id": "TWIN", "agentName": v.AGENT_NAME, "actions": [], "inboundNumber": None})
try:
    r.run()
    check("two agents with our name stop the run instead of picking one", False)
except g.CheckFailed:
    check("two agents with our name stop the run instead of picking one", True)
r.close()

# a changed answer on a read is caught, one guard at a time
def set_(key, val):
    def f(o):
        o[key] = val
        return o
    return f


def action_edit(name, key, val):
    def f(o):
        for a in o["actions"]:
            if a["name"] == name:
                a["actionParameters"][key] = val
        return o
    return f


for label, mangle in (
    ("a stored prompt that differs from the one sent", set_("agentPrompt", "Be nice.")),
    ("a stored welcome line that differs", set_("welcomeMessage", "Hi")),
    ("a stored timezone that differs", set_("timezone", "Asia/Manila")),
    ("a stored call length that differs", set_("maxCallDuration", 900)),
    ("a stored business name that differs", set_("businessName", "Someone Else")),
    ("a transfer number that differs", action_edit("Hand over to the on-call person", "transferToValue", "+15125550199")),
    ("a booking action on another calendar", action_edit("Book a service visit", "calendarId", "OTHERCAL")),
    ("an extraction that writes to another field", action_edit("Save caller ZIP code", "contactFieldId", "OTHERFIELD")),
):
    r = Rig()
    r.state.mangle_agent = mangle
    try:
        r.run()
        check("the read back catches " + label, False)
    except g.CheckFailed:
        check("the read back catches " + label, True)
    r.close()

for label, mangle in (
    ("a calendar open on Saturday", lambda c: c["openHours"].append({"daysOfTheWeek": [6], "hours": []}) or c),
    ("a calendar with no team member", set_("teamMembers", [])),
    ("a calendar of another location", set_("locationId", "ELSEWHERE")),
    ("a calendar with a different slot length", set_("slotDuration", 30)),
):
    r = Rig()
    r.state.mangle_calendar = mangle
    try:
        r.run()
        check("the read back catches " + label, False)
    except g.CheckFailed:
        check("the read back catches " + label, True)
    r.close()

# a prompt that fails its own lint is never sent
real_prompt = v.agent_prompt
v.agent_prompt = lambda zips=None: "Answer the phone."
r = Rig()
try:
    r.run()
    check("a prompt that fails its lint stops the run before anything is created", False)
except g.CheckFailed:
    check("a prompt that fails its lint stops the run before anything is created", r.state.creates == [], str(r.state.creates))
r.close()
v.agent_prompt = real_prompt

# ---- the stand-in itself refuses what the real API refused (so the test cannot pass by accident) ----
r = Rig()
r.run()
a = r.state.agents[0]
st, _ = r.client.request("POST", "/voice-ai/actions", {"agentId": a["id"], "locationId": LOC, "actionType": "APPOINTMENT_BOOKING", "name": "seven days",
                         "actionParameters": {"calendarId": r.state.calendars[0]["id"], "daysOfOfferingDates": 7, "slotsPerDay": 3, "hoursBetweenSlots": 2}})
check("positive control: the stand-in refuses a booking action that offers seven days", st == 400 or st == 422, str(st))
r.close()

# ---- a scope block and a bad token are reported, never a silent pass ----------------------------------
r = Rig()
r.state.refuse_prefix = "/voice-ai"
try:
    r.run()
    check("a token with no Voice AI scope is reported as a scope block", False)
except g.ScopeBlocked as e:
    check("a token with no Voice AI scope is reported as a scope block", "not authorized" in str(e))
r.close()
r = Rig(token="not-the-token")
try:
    r.run()
    check("a bad token stops the run", False)
except g.ScopeBlocked:
    check("a bad token stops the run", True)
r.close()

# ---- the transcript never holds the token --------------------------------------------------------------
r = Rig()
r.run()
check("the call transcript holds no token", TOKEN not in json.dumps(r.client.transcript))
r.close()

print("%d checks passed, %d failed" % (passed, failed))
sys.exit(0 if failed == 0 else 1)
