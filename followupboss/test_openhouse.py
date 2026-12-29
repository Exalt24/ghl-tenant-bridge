"""The sign-in against a stand-in Follow Up Boss server written from the API reference. No account, no key."""
import base64
import json
import pathlib
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import openhouse

LISTING = {"id": "12-sample-street", "action_plan_id": 7, "property": {"street": "12 Sample Street"}}
VISIT = {"first_name": "Sam", "email": "Sam@example.test", "phone": "+15550100", "consent": "yes"}


class StandIn(BaseHTTPRequestHandler):
    events, people, plans, auth = [], [], [], []
    archived = False

    @classmethod
    def reset(cls):
        cls.events, cls.people, cls.plans, cls.auth, cls.archived = [], [], [], [], False

    def answer(self, status, body=None):
        self.send_response(status)
        self.end_headers()
        if body is not None:
            self.wfile.write(json.dumps(body).encode())

    def do_GET(self):
        parts = urllib.parse.urlsplit(self.path)
        query = dict(urllib.parse.parse_qsl(parts.query))
        type(self).auth.append(self.headers.get("Authorization"))
        if parts.path == "/v1/people":
            found = [p for p in self.people if p["email"] == query["email"]]
            return self.answer(200, {"people": found})
        rows = [r for r in self.plans if r["personId"] == int(query["personId"])]
        start = int(query["offset"])
        # One row a page, so a plan on a later page is only found by following the pages.
        self.answer(200, {"_metadata": {"total": len(rows)}, "actionPlansPeople": rows[start:start + 1]})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        type(self).auth.append(self.headers.get("Authorization"))
        if self.path == "/v1/events":
            if self.archived:
                return self.answer(204)
            self.events.append(body)
            email = body["person"]["emails"][0]["value"]
            if any(p["email"] == email for p in self.people):
                return self.answer(200, {})
            self.people.append({"id": 100 + len(self.people), "email": email})
            return self.answer(201, {})
        self.plans.append({"personId": body["personId"], "actionPlanId": body["actionPlanId"], "status": "Running"})
        self.answer(200, {})

    def log_message(self, *args):
        pass


def serve(server):
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return "http://127.0.0.1:%d" % server.server_port


class SignInTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.stand_in = ThreadingHTTPServer(("127.0.0.1", 0), StandIn)
        cls.client = openhouse.Client("made-up-key", serve(cls.stand_in) + "/v1")

    @classmethod
    def tearDownClass(cls):
        cls.stand_in.shutdown()
        cls.stand_in.server_close()

    def setUp(self):
        StandIn.reset()

    def test_new_visitor_gets_the_event_and_the_plan(self):
        self.assertEqual(openhouse.sign_in(self.client, VISIT, LISTING), "plan started")
        event = StandIn.events[0]
        self.assertEqual(event["type"], "Visited Open House")
        self.assertEqual(event["person"]["emails"], [{"value": "sam@example.test"}])
        self.assertEqual(StandIn.plans, [{"personId": 100, "actionPlanId": 7, "status": "Running"}])
        self.assertEqual(StandIn.auth[0], "Basic " + base64.b64encode(b"made-up-key:").decode())

    def test_signing_in_twice_starts_one_plan(self):
        openhouse.sign_in(self.client, VISIT, LISTING)
        self.assertEqual(openhouse.sign_in(self.client, VISIT, LISTING), "already on the plan")
        self.assertEqual(len(StandIn.events), 2)
        self.assertEqual(len(StandIn.plans), 1)

    def test_a_paused_plan_on_a_later_page_is_not_restarted(self):
        StandIn.people.append({"id": 100, "email": "sam@example.test"})
        StandIn.plans += [{"personId": 100, "actionPlanId": 3, "status": "Running"},
                          {"personId": 100, "actionPlanId": 7, "status": "Paused"}]
        self.assertEqual(openhouse.sign_in(self.client, VISIT, LISTING), "already on the plan")
        self.assertEqual(len(StandIn.plans), 2)

    def test_no_consent_means_no_plan(self):
        visit = dict(VISIT, consent="")
        self.assertEqual(openhouse.sign_in(self.client, visit, LISTING), "saved, no follow up asked")
        self.assertEqual(StandIn.plans, [])

    def test_an_archived_lead_source_stops_there(self):
        StandIn.archived = True
        self.assertEqual(openhouse.sign_in(self.client, VISIT, LISTING), "ignored")
        self.assertEqual(StandIn.plans, [])

    def test_a_missing_email_is_refused_before_any_call(self):
        with self.assertRaises(ValueError):
            openhouse.sign_in(self.client, dict(VISIT, email="sam"), LISTING)
        self.assertEqual(StandIn.events, [])

    def test_the_form_the_code_opens_saves_the_visitor(self):
        server = openhouse.make_server(self.client, [LISTING])
        base = serve(server)
        try:
            url = openhouse.form_url(base, LISTING["id"])
            with urllib.request.urlopen(url, timeout=10) as page:
                self.assertIn("12 Sample Street", page.read().decode())
            with urllib.request.urlopen(url, data=urllib.parse.urlencode(VISIT).encode(), timeout=10) as done:
                self.assertEqual(done.status, 200)
            self.assertEqual(len(StandIn.plans), 1)
            with self.assertRaises(urllib.error.HTTPError) as missing:
                urllib.request.urlopen(base + "/signin?listing=nope", timeout=10)
            self.assertEqual(missing.exception.code, 404)
            missing.exception.close()
        finally:
            server.shutdown()
            server.server_close()

    def test_each_code_reads_back_as_its_listing(self):
        import cv2

        with tempfile.TemporaryDirectory() as folder:
            paths = openhouse.write_codes([LISTING], "https://example.test/", folder)
            text = cv2.QRCodeDetector().detectAndDecode(cv2.imread(str(pathlib.Path(paths[0]))))[0]
        self.assertEqual(text, "https://example.test/signin?listing=12-sample-street")


if __name__ == "__main__":
    unittest.main()
