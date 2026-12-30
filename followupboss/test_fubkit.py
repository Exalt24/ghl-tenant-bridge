"""The kit and the Worker together, against a stand-in Follow Up Boss. No account, no key, needs Node 22 or later.

The stand-in copies what the real account did on 2026-12-31: tags merge only with mergeTags, the Trash stage pauses a
lead's plans, the text merge fills a name only from `personId` while the email merge wants `mergePersonId`, events are
listed newest first unless sorted by id, and a task has to hang on a person. D1 is played by SQLite inside Node.
"""
import copy
import datetime
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import threading
import tomllib
import unittest
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import fubkit

HERE = pathlib.Path(__file__).parent
PLAN = fubkit.load_plan()
STAND_IN_PLANS = [{"id": 10 + n, "name": seq["stand_in"]} for n, seq in enumerate(PLAN["sequences"])]
BUILT_PLANS = [{"id": 50 + n, "name": seq["plan"]} for n, seq in enumerate(PLAN["sequences"])]

# Serves worker.mjs on localhost the way Cloudflare would call it, with D1 played by SQLite.
ADAPTER = """
import http from "node:http";
import { pathToFileURL } from "node:url";
import { DatabaseSync } from "node:sqlite";
const worker = (await import(pathToFileURL(process.env.WORKER).href)).default;
const env = { ...process.env };
const sql = new DatabaseSync(":memory:");
let broken = env.BREAK_DB === "1";
const statement = (text, args = []) => ({
  bind: (...values) => statement(text, values),
  first: async () => sql.prepare(text).get(...args) ?? null,
  all: async () => ({ results: sql.prepare(text).all(...args) }),
  run: async () => { sql.prepare(text).run(...args); return {}; },
});
env.DB = {
  prepare: (text) => { if (broken) throw new Error("the store is down"); return statement(text); },
  batch: async (list) => { for (const each of list) await each.run(); return []; },
};
let seen = 0;
if (env.LIMIT_AFTER) env.LIMITER = { limit: async () => ({ success: ++seen <= Number(env.LIMIT_AFTER) }) };
const logs = [];
const server = http.createServer(async (req, res) => {
  const chunks = [];
  for await (const chunk of req) chunks.push(chunk);
  const body = req.method === "GET" ? undefined : Buffer.concat(chunks);
  const url = new URL(req.url, "http://" + req.headers.host);
  if (url.pathname === "/__cron") {
    await worker.scheduled({ scheduledTime: Date.parse(url.searchParams.get("at")) }, env);
    return res.end(sql.prepare("SELECT value FROM meta WHERE key = 'last_run'").get().value);
  }
  if (url.pathname === "/__sql") return res.end(JSON.stringify(sql.prepare(String(body)).all()));
  if (url.pathname === "/__logs") return res.end(JSON.stringify(logs));
  if (url.pathname === "/__break") { broken = url.searchParams.get("on") === "1"; return res.end(); }
  const reply = await worker.fetch(new Request(url.href, { method: req.method, headers: req.headers, body }), env);
  res.writeHead(reply.status, Object.fromEntries(reply.headers));
  res.end(Buffer.from(await reply.arrayBuffer()));
});
server.listen(0, "127.0.0.1", () => {
  process.stdout.write(server.address().port + "\\n");
  console.log = console.error = (...words) => logs.push(words.join(" "));
});
"""


def email_of(person):
    return (person.get("emails") or [{}])[0].get("value")


class State:
    def __init__(self, plans=STAND_IN_PLANS):
        self.action_plans, self.people, self.events, self.applied, self.writes = list(plans), [], [], [], []
        self.templates, self.texts, self.fields, self.tasks = [], [], [], []
        self.busy, self.down, self.archived, self.next_id = 0, False, False, 100
        # (method, start of the path, status) answered with that status instead of being done.
        self.fail, self.today, self.page = [], "2026-12-31", 100
        self.users = [{"id": 1, "isOwner": True, "role": "Broker"}]
        self.me = {"id": 1, "isOwner": True, "connectedEmail": None, "phone": False}

    def new_id(self):
        self.next_id += 1
        return self.next_id

    def person(self, email):
        return next(p for p in self.people if email_of(p) == email)

    def add_person(self, **fields):
        row = dict({"firstName": "Pat", "tags": [], "stage": "Lead", "phones": [],
                    "emails": [{"value": "person%d@example.com" % self.next_id}]}, **fields, id=self.new_id())
        self.people.append(row)
        return row

    def add_event(self, person, kind="Registration", date=None):
        self.events.append({"id": self.new_id(), "personId": person["id"], "type": kind,
                            "created": (date or self.today) + "T10:00:00Z"})

    def enrol(self, person, plan_id, date=None, status="Running"):
        self.applied.append({"id": self.new_id(), "personId": person["id"], "actionPlanId": plan_id,
                             "status": status, "created": (date or self.today) + "T10:00:00Z"})
        return self.applied[-1]

    def plans_of(self, email):
        person = self.person(email)
        return [(a["actionPlanId"], a["status"]) for a in self.applied if a["personId"] == person["id"]]


class StandIn(BaseHTTPRequestHandler):
    # The Worker reuses connections, which keeps a mutation run from using up this machine's ports.
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def answer(self, status, body=None, headers=()):
        data = b"" if body is None else json.dumps(body).encode()
        self.send_response(status)
        for name, value in headers:
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def listing(self, key, rows, query):
        start = int(query.get("next") or query.get("offset", 0))
        # Two rows a page, so anything past the first page is only seen by following the pages.
        page = rows[start:start + 2] if key != "people" else rows
        more = str(start + len(page)) if start + len(page) < len(rows) else None
        self.answer(200, {"_metadata": {"total": len(rows), "next": more}, key: page})

    def cursor(self, key, rows, query, size):
        """A page and the cursor for the next one, as the real lists give them. Newest first."""
        since = int(query.get("next", 10 ** 9))
        left = [r for r in sorted(rows, key=lambda r: -r["id"]) if r["id"] < since]
        page = left[:size]
        more = str(page[-1]["id"]) if len(left) > len(page) else None
        self.answer(200, {"_metadata": {"total": len(rows), "next": more}, key: page})

    def do_GET(self):
        self.handle_any("GET")

    def do_POST(self):
        self.handle_any("POST")

    def do_PUT(self):
        self.handle_any("PUT")

    def handle_any(self, method):
        state = self.server.state
        parts = urllib.parse.urlsplit(self.path)
        query = dict(urllib.parse.parse_qsl(parts.query))
        path = parts.path[len("/v1/"):].split("/")
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length)) if length else {}
        if state.down:
            return self.answer(500, {"errorMessage": "down"})
        for wrong_method, start, status in state.fail:
            if method == wrong_method and "/".join(path).startswith(start):
                return self.answer(status, {"errorMessage": "refused"})
        if state.busy:
            state.busy -= 1
            return self.answer(429, {"errorMessage": "slow down"}, [("Retry-After", "0")])
        if method != "GET" and path[-1] != "merge":
            state.writes.append((method, parts.path))
        collection = path[0]
        if collection in ("templates", "textMessageTemplates"):
            return self.template(method, state, collection, path, query, body)
        if collection == "customFields":
            if method == "GET":
                return self.listing("customfields", state.fields, query)
            state.fields.append({"name": "custom" + body["label"].title().replace(" ", ""), "type": body["type"]})
            return self.answer(201, state.fields[-1])
        if collection == "actionPlans":
            return self.listing("actionPlans", state.action_plans, query)
        if collection == "people":
            return self.people(method, state, path, query, body)
        if collection == "events":
            return self.events(method, state, query, body)
        if collection == "actionPlansPeople":
            if method == "GET":
                rows = state.applied
                if "personId" in query:
                    rows = [a for a in rows if a["personId"] == int(query["personId"])]
                # The whole list comes a few rows at a time, so the sweep has to follow the cursor.
                return self.cursor("actionPlansPeople", rows, query, 2 if "personId" in query else state.page)
            if method == "POST":
                state.enrol({"id": body["personId"]}, body["actionPlanId"])
                return self.answer(200, state.applied[-1])
            row = next(a for a in state.applied if a["id"] == int(path[1]))
            row["status"] = body["status"]
            return self.answer(200, row)
        if collection == "users":
            return self.answer(200, {"users": state.users})
        if collection == "me":
            return self.answer(200, state.me)
        if collection == "tasks":
            if not any(p["id"] == body.get("personId") for p in state.people) or not body.get("assignedUserId"):
                return self.answer(400, {"errorMessage": "a task needs a person and a user"})
            state.tasks.append(dict(body, id=state.new_id()))
            return self.answer(201, state.tasks[-1])
        if collection == "textMessages":
            return self.answer(200, {"_metadata": {"total": 0}, "textmessages": []})
        self.answer(404, {})

    def template(self, method, state, collection, path, query, body):
        rows = state.templates if collection == "templates" else state.texts
        key = "templates" if collection == "templates" else "textmessagetemplates"
        if path[-1] == "merge":
            row = next(r for r in rows if r["id"] == body["templateId"])
            who = body.get("mergePersonId" if collection == "templates" else "personId")
            person = next((p for p in state.people if p["id"] == who), {})
            def fill(text):
                return (text.replace("%contact_first_name%", person.get("firstName", ""))
                        .replace("%agent_first_name%", "Alex")
                        .replace("%custom_listing_video%", person.get("customListingVideo", "")))
            if collection == "templates":
                return self.answer(200, {"subject": fill(row["subject"]), "body": fill(row["body"])})
            return self.answer(200, {"mergedTemplate": fill(row["message"])})
        if method == "GET":
            return self.listing(key, rows, query)
        if method == "POST":
            rows.append(dict(body, id=state.new_id()))
            return self.answer(201, rows[-1])
        row = next(r for r in rows if r["id"] == int(path[1]))
        row.update(body)
        self.answer(200, row)

    def people(self, method, state, path, query, body):
        if method == "GET":
            rows = state.people
            if "id" in query:
                rows = [p for p in rows if str(p["id"]) in query["id"].split(",")]
            if "tags" in query:
                rows = [p for p in rows if set(query["tags"].split(",")) & set(p["tags"])]
            if "email" in query:
                rows = [p for p in rows if email_of(p) == query["email"]]
            if "phone" in query:
                rows = [p for p in rows if query["phone"] in [n["value"].replace("-", "") for n in p["phones"]]]
            return self.listing("people", rows, query)
        if method == "POST":
            state.people.append(dict({"emails": [], "phones": [], "tags": [], "stage": "Lead"}, **body, id=state.new_id()))
            return self.answer(201, state.people[-1])
        row = next(p for p in state.people if p["id"] == int(path[1]))
        if "tags" in body and query.get("mergeTags") == "true":
            body["tags"] = row["tags"] + [t for t in body["tags"] if t not in row["tags"]]
        if body.get("stage") == "Trash":
            for applied in state.applied:
                if applied["personId"] == row["id"]:
                    applied["status"] = "Paused"
        row.update(body)
        self.answer(200, row)

    def events(self, method, state, query, body):
        if method == "GET":
            rows = sorted(state.events, key=lambda e: e["id"], reverse=query.get("sort") != "id")
            if "personId" in query:
                rows = [e for e in rows if e["personId"] == int(query["personId"])]
            if "type" in query:
                rows = [e for e in rows if e["type"] in query["type"].split(",")]
            if "idGreaterThan" in query:
                rows = [e for e in rows if e["id"] > int(query["idGreaterThan"])]
            return self.answer(200, {"events": rows[:int(query.get("limit", 10))]})
        if state.archived:
            return self.answer(204)
        sent = dict(body["person"])
        email = sent["emails"][0]["value"]
        found = [p for p in state.people if email_of(p) == email]
        if found:
            tags = found[0]["tags"] + [t for t in sent.pop("tags", []) if t not in found[0]["tags"]]
            found[0].update(sent, tags=tags)
        else:
            found = [dict({"phones": [], "tags": [], "stage": "Lead"}, **sent, id=state.new_id(), source=body["source"])]
            state.people.append(found[0])
        state.events.append(dict(body, id=state.new_id(), personId=found[0]["id"], created=state.today + "T10:00:00Z"))
        self.answer(201, found[0])


class Quiet(ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        # A Worker that is stopped drops its open connection, which is not an error here.
        if not isinstance(sys.exc_info()[1], ConnectionError):
            super().handle_error(request, client_address)


class Servers(unittest.TestCase):
    """A fresh stand-in account for every test, and a Worker pointed at it."""

    plans = STAND_IN_PLANS

    def setUp(self):
        self.server = Quiet(("127.0.0.1", 0), StandIn)
        self.server.state = self.state = State(self.plans)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = "http://127.0.0.1:%d/v1" % self.server.server_port
        self.api = fubkit.Api("made-up-key", self.base)

    def worker(self, plan=None, **env):
        folder = HERE
        if plan is not None:
            holder = tempfile.TemporaryDirectory()
            self.addCleanup(holder.cleanup)
            folder = pathlib.Path(holder.name)
            for source in HERE.glob("*.mjs"):
                shutil.copy(source, folder)
            (folder / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
        env = dict(os.environ, WORKER=str(folder / "worker.mjs"), FUB_API_KEY="made-up-key", FUB_BASE_URL=self.base,
                   **dict({"DEMO": "1", "STAND_IN": "1"}, **env))
        process = subprocess.Popen(["node", "--input-type=module", "-e", ADAPTER], env=env,
                                   stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        self.addCleanup(process.stdout.close)
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        return "http://127.0.0.1:%d" % int(process.stdout.readline())

    def load(self):
        fubkit.apply(self.api, PLAN, True)

    def run_all(self, worker_url, stand_in=True):
        results = []
        fubkit.run_test(self.api, PLAN, stand_in, worker_url, "2026-12-31",
                        lambda who, claim, ok, detail: results.append((who, claim, ok, detail)))
        return results

    def failures(self, results):
        return [r for r in results if not r[2]]


def visit(**over):
    return dict({"first_name": "Sam", "email": "sam@example.com", "phone": "416-555-0150", "consent": "yes"}, **over)


class PlanTests(unittest.TestCase):
    def problems(self, change):
        plan = copy.deepcopy(PLAN)
        change(plan)
        return " | ".join(fubkit.check(plan))

    def test_the_shipped_plan_is_sound(self):
        self.assertEqual(fubkit.check(PLAN), [])

    def test_every_message_names_the_sender_and_the_way_out(self):
        for template in PLAN["email_templates"]:
            body = fubkit.render_email(template, PLAN)["body"]
            for needed in ("100 Sample Street", "hello@example.com", "Sample Brokerage", '/unsubscribe">Unsubscribe'):
                self.assertIn(needed, body, template["name"])
        for template in PLAN["text_templates"]:
            message = fubkit.render_text(template, PLAN)["message"]
            self.assertIn("Sample Realty Team, Sample Brokerage", message)
            self.assertIn("/unsubscribe", message)
            self.assertIn("Reply STOP to unsubscribe", message)

    def test_a_sender_without_an_address_is_refused(self):
        self.assertIn("mailing_address", self.problems(lambda p: p["sender"].update(mailing_address=" ")))

    def test_implied_consent_runs_out(self):
        self.assertIn("after implied consent ends",
                      self.problems(lambda p: p["sequences"][2]["steps"][-1].update(day=184)))

    def test_voicemail_needs_its_own_box(self):
        self.assertIn("without a voicemail consent box",
                      self.problems(lambda p: p["sequences"][1].update(consent="express")))

    def test_an_unknown_merge_field_is_caught(self):
        self.assertIn("not a merge field",
                      self.problems(lambda p: p["text_templates"][0].update(message="Hi %first_name%")))

    def test_a_missing_template_and_a_spare_one_are_caught(self):
        found = self.problems(lambda p: p["sequences"][0]["steps"][0].update(template="Gone"))
        self.assertIn("uses the template Gone", found)
        self.assertIn("no sequence uses the template Open house 1 - thanks", found)

    def test_a_long_text_is_caught(self):
        self.assertIn("over 300", self.problems(lambda p: p["text_templates"][0].update(message="x" * 290)))

    def test_the_build_sheet_is_the_one_the_plan_writes(self):
        self.assertEqual((HERE / "BUILD_SHEET.md").read_text(encoding="utf-8"), fubkit.sheet(PLAN))
        self.assertIn("| 2 | 1 days | 1 | Create task", fubkit.sheet(PLAN))

    def test_the_committed_code_opens_the_live_page(self):
        import cv2

        listing = PLAN["listings"][0]["id"]
        text = cv2.QRCodeDetector().detectAndDecode(cv2.imread(str(HERE / "qr" / (listing + ".png"))))[0]
        self.assertEqual(text, PLAN["site_url"] + "/signin?listing=" + listing)


class ApplyTests(Servers):
    def test_dry_run_writes_nothing(self):
        done = fubkit.apply(self.api, PLAN, False)
        self.assertEqual({d[2] for d in done}, {"create"})
        self.assertEqual(self.state.writes, [])

    def test_a_second_run_changes_nothing_and_an_edit_updates_one(self):
        self.load()
        count = len(PLAN["email_templates"]), len(PLAN["text_templates"])
        self.assertEqual((len(self.state.templates), len(self.state.texts)), count)
        self.state.writes.clear()
        self.assertEqual({d[2] for d in fubkit.apply(self.api, PLAN, True)}, {"unchanged"})
        self.assertEqual(self.state.writes, [])
        self.state.templates[-1]["subject"] = "Edited by hand"
        done = fubkit.apply(self.api, PLAN, True, overwrite=True)
        self.assertEqual([d[1] for d in done if d[2] != "unchanged"], [PLAN["email_templates"][-1]["name"]])
        self.assertEqual(len(self.state.templates), count[0])

    def test_being_told_to_wait_is_obeyed(self):
        self.api.sleep = lambda seconds: None
        self.state.busy = 2
        self.assertEqual(len(fubkit.apply(self.api, PLAN, False)), 22)

    def test_a_broken_plan_stops_before_the_account(self):
        plan = copy.deepcopy(PLAN)
        plan["sender"]["email"] = ""
        path = HERE / "broken-plan.tmp.json"
        path.write_text(json.dumps(plan), encoding="utf-8")
        self.addCleanup(path.unlink)
        os.environ["FUB_API_KEY"], os.environ["FUB_BASE_URL"] = "made-up-key", self.base
        self.addCleanup(os.environ.pop, "FUB_API_KEY")
        self.addCleanup(os.environ.pop, "FUB_BASE_URL")
        self.assertEqual(fubkit.main(["apply", "--write", "--plan", str(path)]), 1)
        self.assertEqual(self.state.writes, [])


class EndToEndTests(Servers):
    def test_every_sequence_passes_then_passes_again_and_after_retiring(self):
        self.load()
        url = self.worker()
        first = self.run_all(url)
        self.assertEqual(self.failures(first), [])
        people = len(self.state.people)
        self.assertEqual(self.failures(self.run_all(url)), [])
        self.assertEqual(len(self.state.people), people)
        self.assertEqual(len(fubkit.retire(self.api, PLAN, True)), 7)
        self.assertEqual({p["stage"] for p in self.state.people}, {"Trash"})
        self.assertEqual(self.failures(self.run_all(url)), [])
        self.assertIn("Unsubscribed", self.state.person("reese.kitoptout@example.com")["tags"])
        self.assertEqual({s for _, s in self.state.plans_of("reese.kitoptout@example.com")}, {"Paused"})

    def test_without_a_sign_in_page_the_leads_go_in_by_api(self):
        self.load()
        self.assertEqual(self.failures(self.run_all(None)), [])
        self.assertEqual(self.state.person("jamie.kitvisitor@example.com")["customConsentBasis"],
                         "express: email, text, voicemail")

    def test_a_plan_that_is_not_built_fails_the_report(self):
        self.load()
        failed = self.failures(self.run_all(None, stand_in=False))
        self.assertEqual(len(failed), len(PLAN["sequences"]))
        self.assertIn("not built yet", failed[0][3])

    def test_a_template_missing_from_the_account_fails_the_report(self):
        failed = self.failures(self.run_all(None))
        self.assertTrue(any("is not in the account" in f[3] for f in failed))

    def test_retire_leaves_alone_anyone_it_did_not_tag(self):
        self.state.people.append({"id": 1, "emails": [{"value": "robin.kitbuyer@example.com"}], "tags": [],
                                  "stage": "Lead"})
        self.assertEqual(fubkit.retire(self.api, PLAN, True), [])
        self.state.people[0]["tags"] = [fubkit.TEST_TAG]
        self.assertEqual(len(fubkit.retire(self.api, PLAN, False)), 1)
        self.assertEqual(self.state.writes, [])


class WorkerTests(Servers):
    def post(self, url, fields, path="/signin?listing=12-sample-street"):
        return fubkit.post_form(url + path, fields)

    def test_an_unticked_box_starts_nothing(self):
        url = self.worker()
        self.assertEqual(self.post(url, visit(consent="")), 200)
        self.assertEqual(self.state.applied, [])
        self.assertEqual(self.state.events[0]["source"], "Open house QR (no follow up)")
        self.assertEqual(self.state.person("sam@example.com")["customConsentBasis"], "none")
        self.assertIn("email and text no", self.state.events[0]["message"])

    def test_each_box_starts_only_its_own_plan(self):
        url = self.worker()
        self.post(url, visit())
        self.assertEqual(self.state.plans_of("sam@example.com"), [(10, "Running")])
        self.post(url, visit(voicemail="yes"))
        self.post(url, visit(voicemail="yes"))
        self.assertEqual(self.state.plans_of("sam@example.com"), [(10, "Running"), (11, "Running")])
        self.assertEqual(self.state.person("sam@example.com")["customConsentBasis"],
                         "express: email, text, voicemail")

    def test_voicemail_without_a_phone_is_not_started(self):
        url = self.worker()
        self.post(url, visit(consent="", voicemail="yes", phone=""))
        self.assertEqual(self.state.applied, [])

    def test_a_later_visit_without_a_tick_keeps_the_consent_on_file(self):
        url = self.worker()
        self.post(url, visit())
        self.post(url, visit(consent=""))
        self.assertEqual(self.state.person("sam@example.com")["customConsentBasis"], "express: email, text")

    def test_the_demo_page_refuses_a_real_person(self):
        url = self.worker()
        self.assertEqual(self.post(url, visit(email="sam@realmail.org")), 400)
        self.assertEqual(self.post(url, visit(phone="416-234-5678")), 400)
        self.assertEqual(self.post(url, {"contact": "sam@realmail.org"}, "/unsubscribe"), 400)
        self.assertEqual(self.state.writes, [])

    def test_switched_off_demo_takes_a_real_address(self):
        url = self.worker(DEMO="0")
        self.assertEqual(self.post(url, visit(email="sam@realmail.org", phone="416-234-5678")), 200)
        self.assertEqual(len(self.state.people), 1)

    def test_bad_forms_and_robots_reach_nothing(self):
        url = self.worker()
        self.assertEqual(self.post(url, visit(email="sam")), 400)
        self.assertEqual(self.post(url, visit(phone="12345")), 400)
        self.assertEqual(self.post(url, visit(leave_blank="Acme")), 200)
        self.assertEqual(self.post(url, visit(last_name="x" * 11_000)), 400)
        self.assertEqual(self.post(url, visit(), "/signin?listing=nope"), 404)
        self.assertEqual(self.state.writes, [])

    def test_too_many_tries_are_turned_away(self):
        url = self.worker(LIMIT_AFTER="1")
        self.assertEqual(self.post(url, visit()), 200)
        self.assertEqual(self.post(url, visit(email="two@example.com")), 429)
        self.assertEqual(len(self.state.people), 1)

    def test_the_visitor_is_told_when_nothing_saved(self):
        url = self.worker(BREAK_DB="1")
        self.state.down = True
        self.assertEqual(self.post(url, visit()), 502)

    def test_being_told_to_wait_still_saves_the_visitor(self):
        url = self.worker()
        self.state.busy = 2
        self.assertEqual(self.post(url, visit()), 200)
        self.assertEqual(self.state.plans_of("sam@example.com"), [(10, "Running")])

    def test_an_archived_lead_source_stops_there(self):
        url = self.worker()
        self.state.archived = True
        self.assertEqual(self.post(url, visit()), 200)
        self.assertEqual(self.state.applied, [])
        # Nothing to try again either: the account was asked to ignore this source.
        with urllib.request.urlopen(url + "/__sql", data=b"SELECT * FROM queue", timeout=30) as reply:
            self.assertEqual(json.loads(reply.read()), [])

    def test_a_plan_not_built_is_said_on_the_person(self):
        url = self.worker(STAND_IN="0")
        self.assertEqual(self.post(url, visit()), 200)
        self.assertEqual(self.state.applied, [])
        self.assertIn("Follow up not started", self.state.person("sam@example.com")["tags"])

    def test_the_built_plan_is_used_once_it_exists(self):
        self.state.action_plans = STAND_IN_PLANS + BUILT_PLANS
        url = self.worker(STAND_IN="0")
        self.post(url, visit())
        self.assertEqual(self.state.plans_of("sam@example.com"), [(50, "Running")])

    def test_unsubscribing_by_phone_pauses_and_stays_that_way(self):
        url = self.worker()
        self.post(url, visit(voicemail="yes"))
        self.assertEqual(self.post(url, {"contact": "+1 (416) 555-0150"}, "/unsubscribe"), 200)
        person = self.state.person("sam@example.com")
        self.assertEqual((person["customConsentBasis"], "Unsubscribed" in person["tags"]), ("withdrawn", True))
        self.post(url, visit(voicemail="yes"))
        self.assertEqual({s for _, s in self.state.plans_of("sam@example.com")}, {"Paused"})
        self.assertEqual(self.state.person("sam@example.com")["customConsentBasis"], "withdrawn")

    def test_an_unknown_address_gets_the_same_answer(self):
        url = self.worker()
        self.assertEqual(self.post(url, {"contact": "nobody@example.com"}, "/unsubscribe"), 200)
        self.assertEqual(self.state.writes, [])

    def test_the_page_says_who_is_asking_and_ticks_nothing(self):
        url = self.worker()
        with urllib.request.urlopen(url + "/signin?listing=12-sample-street", timeout=30) as reply:
            page = reply.read().decode()
        for needed in ("100 Sample Street, Sampleton", fubkit.fill(PLAN["consent_wording"]["voicemail"], PLAN),
                       'href="/unsubscribe"'):
            self.assertIn(needed, page)
        self.assertNotIn("checked", page)


class SenderTests(Servers):
    """What the owner types once in `sender` is what every box, message and script says."""

    def owned(self):
        plan = copy.deepcopy(PLAN)
        plan["sender"] = {"business": "Maple Homes", "brokerage": "North Shore Realty Ltd.", "email": "kim@maplehomes.ca",
                          "mailing_address": "5 King Street, Guelph, Ontario N1H 1A1", "phone": "519-824-1234"}
        plan["site_url"] = "https://signin.maplehomes.ca"
        plan["listings"] = [{"id": "9-king", "video": "https://youtu.be/abc",
                             "property": {"street": "9 King Street", "city": "Guelph"}}]
        return plan

    def test_the_sender_reaches_the_boxes_the_footers_and_the_voicemail_script(self):
        plan = self.owned()
        with urllib.request.urlopen(self.worker(plan) + "/signin?listing=9-king", timeout=30) as reply:
            page = reply.read().decode()
        self.assertIn("Yes, Maple Homes, North Shore Realty Ltd., may email and text me", page)
        self.assertIn("Yes, Maple Homes may also leave me a recorded voicemail.", page)
        sheet = fubkit.sheet(plan)
        self.assertIn("this is Maple Homes with North Shore Realty Ltd.", sheet)
        self.assertIn("call or text us at 519-824-1234", sheet)
        self.assertIn("North Shore Realty Ltd.", fubkit.render_email(plan["email_templates"][0], plan)["body"])
        self.assertIn("North Shore Realty Ltd.", fubkit.render_text(plan["text_templates"][0], plan)["message"])
        for words in (page, sheet):
            self.assertNotIn("Sample Realty Team", words)
            self.assertNotIn("416-555-0100", words)

    def test_a_brokerage_is_required_and_the_wording_has_to_take_it(self):
        plan = copy.deepcopy(PLAN)
        plan["sender"]["brokerage"] = " "
        self.assertIn("no brokerage", " ".join(fubkit.check(plan)))
        plan = copy.deepcopy(PLAN)
        plan["consent_wording"]["follow_up"] = "Yes, Sample Realty Team may email me."
        plan["sequences"][1]["voicemail_script"] = "Call 416-555-0100"
        found = " ".join(fubkit.check(plan))
        self.assertIn("the follow up box does not take {brokerage}", found)
        self.assertIn("the voicemail script does not take {phone}", found)

    def test_sample_names_are_refused_once_demo_is_off(self):
        found = " | ".join(fubkit.check(PLAN, live=True))
        for needed in ("business is still", "brokerage is still", "mailing_address is still", "email is still",
                       "phone is still", "site_url is still", "sample home", "example video link"):
            self.assertIn(needed, found)
        self.assertEqual(fubkit.check(self.owned(), live=True), [])

    def test_check_reads_demo_from_the_worker_config(self):
        with tempfile.TemporaryDirectory() as folder:
            plan = pathlib.Path(folder, "plan.json")
            plan.write_text(json.dumps(PLAN), encoding="utf-8")
            config = pathlib.Path(folder, "wrangler.toml")
            config.write_text('[vars]\nDEMO = "1"\n', encoding="utf-8")
            self.assertEqual(fubkit.main(["check", "--plan", str(plan)]), 0)
            config.write_text('[vars]\nDEMO = "0"\n', encoding="utf-8")
            self.assertEqual(fubkit.main(["check", "--plan", str(plan)]), 1)

    def test_a_deploy_runs_the_check(self):
        config = tomllib.loads((HERE / "wrangler.toml").read_text(encoding="utf-8"))
        self.assertEqual(config["build"]["command"], "python fubkit.py check")
        self.assertEqual(config["triggers"]["crons"], ["*/5 * * * *"])
        self.assertEqual(config["d1_databases"], [{"binding": "DB"}])


class SheetTests(Servers):
    def test_every_go_live_step_is_there_in_order(self):
        sheet = fubkit.sheet(PLAN)
        steps = ["npx wrangler login", "system-registration", "email inbox", "texting number", "SPF, DKIM and DMARC",
                 "python fubkit.py preflight", "Edit `plan.json`", "your own domain before any code is printed",
                 "run `python fubkit.py sheet`", "python fubkit.py apply --write", "python fubkit.py consent",
                 "npx wrangler deploy", "npx wrangler secret put FUB_API_KEY", "npx wrangler secret put FUB_SYSTEM_KEY",
                 "Build the action plans", "python fubkit.py test --write", 'Set `DEMO = "0"`',
                 "Now switch on the automations", "python fubkit.py qr"]
        at = [sheet.index(step) for step in steps]
        self.assertEqual(at, sorted(at))

    def test_it_covers_the_handover_the_bill_and_the_work_by_hand(self):
        sheet = fubkit.sheet(PLAN)
        for needed in ("Admin > API > Create API Key", "delete its key under Admin > API", "Never use an Auto Outreach",
                       "| **Total needed** | **69** |", "With every optional line: **275**.",
                       "| Open House Visitor | 1 | 1 | 0 |", "| Online Buyer Lead | 2 | 1 | 0 |",
                       "| Seller Valuation Lead | 1 | 0 | 1 |", "**Pause after you talk.**"):
            self.assertIn(needed.lower(), sheet.lower())

    def test_nothing_reaches_a_real_lead_before_the_pages_take_real_addresses(self):
        sheet = fubkit.sheet(PLAN)
        for needed in ("Leave the automations, the Lead Flow rules and the first texts for step 13",
                       "Do this at step 13, not before.", "Switch these on at step 13.", "set at step 13",
                       "your own plans too", "never the sample one", "not checked here"):
            self.assertIn(needed, sheet)

    def test_it_says_what_to_do_when_life_does_not_follow_the_plan(self):
        sheet = fubkit.sheet(PLAN)
        for needed in ("as soon as they accept an offer", "Any reply, call or text asking to stop",
                       "every DNS record is copied first", "| Once a year | USD |", "Record the listing's video first"):
            self.assertIn(needed, sheet)

    def test_the_wording_fits_every_kind_of_client(self):
        words = {t["name"]: t["subject"] + " " + " ".join(t["paragraphs"]) for t in PLAN["email_templates"]}
        for name, text in words.items():
            if name.startswith("Past client"):
                for assumed in ("new place", "the move", "your home", "near yours"):
                    self.assertNotIn(assumed, text, name)
        self.assertIn("set up a call", words["Listing 2 - first week"])

    def test_preflight_says_what_is_missing(self):
        found = dict((words.split(",")[0].split(":")[0], ready) for ready, words in
                     fubkit.preflight(self.api, PLAN, None))
        self.assertEqual(set(found.values()), {False})
        self.load()
        self.state.me.update(connectedEmail={"email": "kim@example.com"}, phone="(519) 824-1234")
        self.state.action_plans = BUILT_PLANS
        self.assertEqual({ready for ready, _ in fubkit.preflight(self.api, PLAN, "a-key")}, {True})


class VideoTests(Servers):
    def test_the_box_asks_about_another_agent(self):
        with urllib.request.urlopen(self.worker() + "/signin?listing=12-sample-street", timeout=30) as reply:
            self.assertIn("working with another real estate agent", reply.read().decode())

    def test_each_person_gets_the_video_of_the_home_they_visited(self):
        plan = copy.deepcopy(PLAN)
        plan["listings"].append({"id": "9-king", "video": "https://youtu.be/abc", "property": {"street": "9 King"}})
        url = self.worker(plan)
        fubkit.post_form(url + "/signin?listing=9-king", visit())
        self.assertEqual(self.state.person("sam@example.com")["customListingVideo"], "9-king")
        body = fubkit.render_email(plan["email_templates"][2], plan)["body"]
        self.assertIn('/video?home=%custom_listing_video%"', body)
        for listing in plan["listings"]:
            with self.assertRaises(urllib.error.HTTPError) as sent:
                urllib.request.build_opener(NoRedirect).open(url + "/video?home=" + listing["id"], timeout=30)
            self.assertEqual((sent.exception.code, sent.exception.headers["Location"]), (302, listing["video"]))
            sent.exception.close()
        self.assertEqual(status_of(url + "/video?home=nope"), 404)

    def test_a_listing_without_a_video_is_refused(self):
        plan = copy.deepcopy(PLAN)
        del plan["listings"][0]["video"]
        self.assertIn("no https video link", " ".join(fubkit.check(plan)))


class ApplyOverwriteTests(Servers):
    def test_wording_edited_in_the_app_is_shown_and_kept(self):
        self.load()
        self.state.templates[0]["subject"] = "My own words"
        self.state.texts[0]["message"] = "Also mine"
        self.state.writes.clear()
        done = fubkit.apply(self.api, PLAN, True)
        differs = [d for d in done if d[2] == "differs"]
        self.assertEqual(len(differs), 2)
        self.assertIn('the account has "My own words"', differs[0][3][0])
        self.assertEqual(self.state.writes, [])
        fubkit.apply(self.api, PLAN, True, overwrite=True)
        self.assertEqual(self.state.templates[0]["subject"], PLAN["email_templates"][0]["subject"])


class ConsentFileTests(Servers):
    TODAY = datetime.date(2026, 12, 31)

    def record(self, rows, write=True):
        return dict(fubkit.record_consent(self.api, rows, write, self.TODAY))

    def row(self, email="old@example.com", basis="purchase", date="2026-03-01"):
        return {"email": email, "basis": basis, "date": date}

    def test_a_basis_and_date_are_recorded_and_a_dry_run_writes_nothing(self):
        person = self.state.add_person(emails=[{"value": "old@example.com"}])
        self.assertEqual(self.record([self.row()], write=False)["old@example.com"],
                         "recorded implied business, 2026-03-01")
        self.assertEqual(self.state.writes, [])
        self.record([self.row()])
        self.assertEqual((person["customConsentBasis"], person["customConsentDate"]), ("implied business", "2026-03-01"))

    def test_a_no_a_yes_and_a_longer_basis_are_left_alone(self):
        for number, on_file in enumerate([{"customConsentBasis": "withdrawn"}, {"tags": ["Unsubscribed"]},
                                          {"customConsentBasis": "express: email, text"},
                                          {"customConsentBasis": "implied business", "customConsentDate": "2026-02-01"}]):
            email = "kept%d@example.com" % number
            self.state.add_person(emails=[{"value": email}], **on_file)
            self.assertIn("kept", self.record([self.row(email, "inquiry", "2026-03-01")])[email])
        self.assertEqual(self.state.writes, [])

    def test_a_row_that_cannot_be_trusted_is_refused(self):
        self.state.add_person(emails=[{"value": "old@example.com"}])
        for bad in (self.row(basis="friend"), self.row(date="03/01/2026"), self.row(date="2027-01-01")):
            self.assertIn("refused", self.record([bad])["old@example.com"])
        self.assertIn("not found", self.record([self.row("nobody@example.com")])["nobody@example.com"])
        self.assertEqual(self.state.writes, [])

    def test_the_command_reads_a_csv_file(self):
        person = self.state.add_person(emails=[{"value": "old@example.com"}])
        os.environ["FUB_API_KEY"], os.environ["FUB_BASE_URL"] = "made-up-key", self.base
        self.addCleanup(os.environ.pop, "FUB_API_KEY")
        self.addCleanup(os.environ.pop, "FUB_BASE_URL")
        with tempfile.TemporaryDirectory() as folder:
            path = pathlib.Path(folder, "old.csv")
            path.write_text("\ufeffEmail,Basis,Date\nOld@example.com,Purchase,2026-03-01\n", encoding="utf-8")
            self.assertEqual(fubkit.main(["consent", "--csv", str(path), "--write"]), 0)
        self.assertEqual(person["customConsentBasis"], "implied business")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def status_of(url, data=None):
    try:
        with urllib.request.urlopen(url, data=data, timeout=30) as reply:
            return reply.status
    except urllib.error.HTTPError as error:
        error.close()
        return error.code


class FormTests(Servers):
    SIGNIN = "/signin?listing=12-sample-street"

    def answer(self, url, fields):
        try:
            with urllib.request.urlopen(url, data=urllib.parse.urlencode(fields).encode(), timeout=30) as reply:
                return reply.status, reply.read().decode()
        except urllib.error.HTTPError as error:
            with error:
                return error.code, error.read().decode()

    def test_a_voicemail_only_tick_keeps_off_the_source_that_texts(self):
        url = self.worker() + self.SIGNIN
        self.answer(url, visit(consent="", voicemail="yes"))
        self.assertEqual(self.state.events[-1]["source"], "Open house QR (voicemail only)")
        self.assertEqual(self.state.plans_of("sam@example.com"), [(11, "Running")])
        self.answer(url, visit(voicemail="yes"))
        self.assertEqual(self.state.events[-1]["source"], "Open house QR")

    def test_a_visitor_with_an_agent_is_not_followed_up(self):
        url = self.worker() + self.SIGNIN
        self.assertEqual(self.answer(url, visit(has_agent="yes", voicemail="yes"))[0], 200)
        person = self.state.person("sam@example.com")
        self.assertEqual(self.state.applied, [])
        self.assertIn("Has an agent", person["tags"])
        self.assertEqual(self.state.events[-1]["source"], "Open house QR (no follow up)")
        self.assertEqual(person["customConsentBasis"], "none")

    def test_saying_they_have_an_agent_pauses_what_was_running_and_a_new_tick_clears_it(self):
        url = self.worker() + self.SIGNIN
        self.answer(url, visit())
        self.answer(url, visit(consent="", has_agent="yes"))
        self.assertEqual(self.state.plans_of("sam@example.com"), [(10, "Paused")])
        self.answer(url, visit(consent=""))
        self.assertIn("Has an agent", self.state.person("sam@example.com")["tags"])
        self.answer(url, visit())
        self.assertNotIn("Has an agent", self.state.person("sam@example.com")["tags"])
        self.assertIn("Open house", self.state.person("sam@example.com")["tags"])

    def test_an_error_gives_the_form_back_filled_in(self):
        url = self.worker() + self.SIGNIN
        status, page = self.answer(url, visit(first_name='Sam "<b>', phone="123", has_agent="yes"))
        self.assertEqual(status, 400)
        self.assertIn("ten digit phone", page)
        self.assertIn('value="Sam &#34;&#60;b&#62;"', page)
        self.assertIn('value="sam@example.com"', page)
        self.assertIn("name=has_agent value=yes checked", page)
        self.assertNotIn("name=voicemail value=yes checked", page)
        status, page = self.answer(url.replace(self.SIGNIN, "/unsubscribe"), {"contact": "123"})
        self.assertEqual(status, 400)
        self.assertIn('value="123"', page)
        status, page = self.answer(url, visit(last_name="x" * 11_000))
        self.assertIn('href="%s"' % self.SIGNIN, page)

    def test_a_web_address_is_not_a_name(self):
        url = self.worker() + self.SIGNIN
        for name in ({"first_name": "http://spam.test"}, {"last_name": "buy at www.spam"}, {"first_name": "win.com"}):
            self.assertEqual(self.answer(url, visit(**name))[0], 400)
        self.assertEqual(self.state.writes, [])

    def test_the_hidden_field_has_a_name_browsers_do_not_fill_and_is_logged(self):
        base = self.worker()
        with urllib.request.urlopen(base + self.SIGNIN, timeout=30) as reply:
            page = reply.read().decode()
        self.assertNotIn("name=company", page)
        self.assertIn("name=leave_blank", page)
        self.answer(base + self.SIGNIN, visit(leave_blank="x"))
        with urllib.request.urlopen(base + "/__logs", timeout=30) as reply:
            self.assertIn("hidden field was filled", reply.read().decode())
        self.assertEqual(self.state.writes, [])

    def test_the_form_and_the_privacy_page_say_who_keeps_what_and_where(self):
        base = self.worker()
        with urllib.request.urlopen(base + self.SIGNIN, timeout=30) as reply:
            page = reply.read().decode()
        self.assertIn("may store them in the United States", page)
        self.assertIn('href="/privacy"', page)
        with urllib.request.urlopen(base + "/privacy", timeout=30) as reply:
            page = reply.read().decode()
        for needed in ("Sample Brokerage", PLAN["privacy"]["retention"], "United States", "hello@example.com"):
            self.assertIn(needed, page)

    def test_a_code_works_only_during_its_open_house(self):
        for window, expected in ((("2020-01-01T13:00:00-05:00", "2020-01-01T16:00:00-05:00"), 403),
                                 (("2999-01-01T13:00:00-05:00", "2999-01-01T16:00:00-05:00"), 403),
                                 (("2020-01-01T13:00:00-05:00", "2999-01-01T16:00:00-05:00"), 200)):
            plan = copy.deepcopy(PLAN)
            plan["listings"][0]["open"] = dict(zip(("from", "to"), window))
            url = self.worker(plan) + self.SIGNIN
            self.assertEqual(status_of(url), expected, window)
            self.assertEqual(self.answer(url, visit())[0], expected, window)
        self.assertEqual(len(self.state.people), 1)

    def test_an_open_window_has_to_make_sense(self):
        for window in ({"from": "2027-01-01T16:00:00-05:00", "to": "2027-01-01T13:00:00-05:00"},
                       {"from": "2027-01-01T13:00:00", "to": "2027-01-01T16:00:00"}, {"from": "today"}):
            plan = copy.deepcopy(PLAN)
            plan["listings"][0]["open"] = window
            self.assertIn("needs open from and to", " ".join(fubkit.check(plan)))
        plan = copy.deepcopy(PLAN)
        plan["daily_cap"] = 0
        self.assertIn("daily_cap", " ".join(fubkit.check(plan)))

    def test_the_day_has_a_cap(self):
        plan = copy.deepcopy(PLAN)
        plan["daily_cap"] = 2
        url = self.worker(plan) + self.SIGNIN
        self.assertEqual([self.answer(url, visit(email="v%d@example.com" % n))[0] for n in range(4)],
                         [200, 200, 429, 429])
        self.assertEqual(len(self.state.people), 2)

    def test_two_records_on_one_email_are_both_looked_at(self):
        for tags in ([], ["Unsubscribed"]):
            self.state.add_person(emails=[{"value": "sam@example.com"}], tags=list(tags))
        url = self.worker() + self.SIGNIN
        self.answer(url, visit())
        self.assertEqual(self.state.applied, [])


if __name__ == "__main__":
    unittest.main()
