"""A stand-in Zoho: token endpoint, paged task list, time log add, and one expired token."""

import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from zohoprojects import ZohoError, ZohoProjects, budget_report


def task(tasklist, billable, other="0.0"):
    return {"tasklist": {"name": tasklist}, "log_hours": {"billable_hours": billable, "non_billable_hours": other}}


class StandIn(BaseHTTPRequestHandler):
    tasks = [task("Lead follow up", "1.0") for _ in range(101)]
    logs, seen, tokens = [], [], 0

    def log_message(self, *args):
        pass

    def reply(self, code, body):
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def authorised(self):
        # The first token is treated as expired, so the client has to refresh once.
        if self.headers.get("Authorization") != "Zoho-oauthtoken token-2":
            self.reply(401, {"error": "expired"})
            return False
        return True

    def do_GET(self):
        if not self.authorised():
            return
        query = dict(part.split("=") for part in self.path.split("?")[1].split("&"))
        start = int(query["index"]) - 1
        StandIn.seen.append(self.path.split("?")[0])
        self.reply(200, {"tasks": StandIn.tasks[start:start + int(query["range"])]})

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        if self.path == "/oauth/v2/token":
            if b"refresh_token=good" not in body:
                return self.reply(200, {"error": "invalid_code"})
            StandIn.tokens += 1
            return self.reply(200, {"access_token": f"token-{StandIn.tokens}"})
        if not self.authorised():
            return
        StandIn.logs.append((self.path, json.loads(body)))
        self.reply(201, {"log_hour": "01:30"})


class ZohoTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), StandIn)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        StandIn.tokens, StandIn.logs, StandIn.seen = 0, [], []

    def client(self, refresh="good"):
        return ZohoProjects("portal1", "id", "secret", refresh, api=self.url, accounts=self.url)

    def test_every_page_is_read_and_an_expired_token_is_refreshed(self):
        found = self.client().tasks("p1")
        self.assertEqual(len(found), 101)
        self.assertEqual(StandIn.tokens, 2)
        self.assertEqual(StandIn.seen, ["/restapi/portal/portal1/projects/p1/tasks/"] * 2)

    def test_time_is_logged_against_the_task(self):
        self.client().log_time("p1", "t9", "2026-12-31", "01.30", "Built the reminder workflow")
        path, body = StandIn.logs[0]
        self.assertEqual(path, "/api/v3/portal/portal1/projects/p1/log")
        self.assertEqual(body["module"], {"id": "t9", "type": "task"})
        self.assertEqual((body["hours"], body["bill_status"]), ("01.30", "Billable"))

    def test_a_bad_refresh_token_is_named(self):
        with self.assertRaisesRegex(ZohoError, "invalid_code"):
            self.client("bad").tasks("p1")

    def test_budget_states(self):
        tasks = [task("A", "3.0", "1.0"), task("B", "8.0"), task("C", "11.0"), task("D", "1.0")]
        rows = {r["tasklist"]: r for r in budget_report(tasks, {"A": 10, "B": 10, "C": 10, "E": 5}, rate=9)}
        self.assertEqual(rows["A"], {"tasklist": "A", "logged": 4.0, "approved": 10, "cost": 36.0, "state": "within budget"})
        self.assertEqual(rows["B"]["state"], "ask before going on")
        self.assertEqual(rows["C"]["state"], "over budget")
        self.assertEqual(rows["D"]["state"], "no approval on file")
        self.assertEqual(rows["E"]["logged"], 0.0)


if __name__ == "__main__":
    unittest.main()
