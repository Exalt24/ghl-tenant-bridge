"""The kit and the Worker together, against a stand-in Follow Up Boss. No account, no key, needs Node 22 or later.

The stand-in copies what the real account did on 2026-12-31: tags merge only with mergeTags, the Trash stage pauses a
lead's plans, and the text merge fills a name only from `personId` while the email merge wants `mergePersonId`.
"""
import copy
import json
import os
import pathlib
import subprocess
import sys
import threading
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

# Serves worker.mjs on localhost the way Cloudflare would call it.
ADAPTER = """
import http from "node:http";
import { pathToFileURL } from "node:url";
const worker = (await import(pathToFileURL(process.env.WORKER).href)).default;
const env = { ...process.env };
let seen = 0;
if (env.LIMIT_AFTER) env.LIMITER = { limit: async () => ({ success: ++seen <= Number(env.LIMIT_AFTER) }) };
const server = http.createServer(async (req, res) => {
  const chunks = [];
  for await (const chunk of req) chunks.push(chunk);
  const body = req.method === "GET" ? undefined : Buffer.concat(chunks);
  const reply = await worker.fetch(new Request("http://" + req.headers.host + req.url,
    { method: req.method, headers: req.headers, body }), env);
  res.writeHead(reply.status, Object.fromEntries(reply.headers));
  res.end(Buffer.from(await reply.arrayBuffer()));
});
server.listen(0, "127.0.0.1", () => console.log(server.address().port));
"""


class State:
    def __init__(self, plans=STAND_IN_PLANS):
        self.action_plans, self.people, self.events, self.applied, self.writes = list(plans), [], [], [], []
        self.templates, self.texts, self.fields = [], [], []
        self.busy, self.down, self.archived, self.next_id = 0, False, False, 100

    def new_id(self):
        self.next_id += 1
        return self.next_id

    def person(self, email):
        return next(p for p in self.people if p["emails"][0]["value"] == email)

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
        start = int(query.get("offset", 0))
        # Two rows a page, so anything past the first page is only seen by following the pages.
        self.answer(200, {"_metadata": {"total": len(rows)}, key: rows[start:start + 2] if key != "people" else rows})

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
                rows = [a for a in state.applied if a["personId"] == int(query["personId"])]
                return self.listing("actionPlansPeople", rows, query)
            if method == "POST":
                state.applied.append(dict(body, id=state.new_id(), status="Running"))
                return self.answer(200, state.applied[-1])
            row = next(a for a in state.applied if a["id"] == int(path[1]))
            row["status"] = body["status"]
            return self.answer(200, row)
        if collection == "textMessages":
            return self.answer(200, {"_metadata": {"total": 0}, "textmessages": []})
        self.answer(404, {})

    def template(self, method, state, collection, path, query, body):
        rows = state.templates if collection == "templates" else state.texts
        key = "templates" if collection == "templates" else "textmessagetemplates"
        if path[-1] == "merge":
            row = next(r for r in rows if r["id"] == body["templateId"])
            who = body.get("mergePersonId" if collection == "templates" else "personId")
            name = next((p["firstName"] for p in state.people if p["id"] == who), "")
            def fill(text):
                return text.replace("%contact_first_name%", name).replace("%agent_first_name%", "Alex")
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
            if "email" in query:
                rows = [p for p in rows if p["emails"][0]["value"] == query["email"]]
            if "phone" in query:
                rows = [p for p in rows if query["phone"] in [n["value"].replace("-", "") for n in p["phones"]]]
            return self.listing("people", rows, query)
        if method == "POST":
            state.people.append(dict({"phones": [], "tags": [], "stage": "Lead"}, **body, id=state.new_id()))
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
            rows = [e for e in state.events if e["personId"] == int(query["personId"])]
            return self.answer(200, {"events": rows})
        if state.archived:
            return self.answer(204)
        sent = dict(body["person"])
        email = sent["emails"][0]["value"]
        found = [p for p in state.people if p["emails"][0]["value"] == email]
        if found:
            tags = found[0]["tags"] + [t for t in sent.pop("tags", []) if t not in found[0]["tags"]]
            found[0].update(sent, tags=tags)
        else:
            found = [dict({"phones": [], "tags": [], "stage": "Lead"}, **sent, id=state.new_id(), source=body["source"])]
            state.people.append(found[0])
        state.events.append(dict(body, personId=found[0]["id"]))
        self.answer(201, {})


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

    def worker(self, **env):
        env = dict(os.environ, WORKER=str(HERE / "worker.mjs"), FUB_API_KEY="made-up-key", FUB_BASE_URL=self.base,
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
            for needed in ("100 Sample Street", "hello@example.com", '/unsubscribe">Unsubscribe'):
                self.assertIn(needed, body, template["name"])
        for template in PLAN["text_templates"]:
            message = fubkit.render_text(template, PLAN)["message"]
            self.assertIn("Sample Realty Team", message)
            self.assertIn("/unsubscribe", message)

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
        done = fubkit.apply(self.api, PLAN, True)
        self.assertEqual([d[1] for d in done if d[2] != "unchanged"], [PLAN["email_templates"][-1]["name"]])
        self.assertEqual(len(self.state.templates), count[0])

    def test_being_told_to_wait_is_obeyed(self):
        self.api.sleep = lambda seconds: None
        self.state.busy = 2
        self.assertEqual(len(fubkit.apply(self.api, PLAN, False)), 21)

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
        self.assertEqual(self.post(url, visit(company="Acme")), 200)
        self.assertEqual(self.post(url, visit(last_name="x" * 11_000)), 400)
        self.assertEqual(self.post(url, visit(), "/signin?listing=nope"), 404)
        self.assertEqual(self.state.writes, [])

    def test_too_many_tries_are_turned_away(self):
        url = self.worker(LIMIT_AFTER="1")
        self.assertEqual(self.post(url, visit()), 200)
        self.assertEqual(self.post(url, visit(email="two@example.com")), 429)
        self.assertEqual(len(self.state.people), 1)

    def test_the_visitor_is_told_when_nothing_saved(self):
        url = self.worker()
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
        for needed in ("100 Sample Street, Sampleton", PLAN["consent_wording"]["voicemail"], 'href="/unsubscribe"'):
            self.assertIn(needed, page)
        self.assertNotIn("checked", page)


if __name__ == "__main__":
    unittest.main()
