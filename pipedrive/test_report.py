"""The report against a stand-in Pipedrive server written from the v2 API reference. No account, no token."""
import json
import threading
import unittest
import urllib.parse
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import report

NOW = datetime(2026, 1, 20, tzinfo=timezone.utc)


def deal(deal_id, stage, status="open", done=1, undone=1, changed="2026-01-19T00:00:00Z"):
    return {"id": deal_id, "title": "Seller %d" % deal_id, "stage_id": stage, "status": status,
            "done_activities_count": done, "undone_activities_count": undone,
            "add_time": "2026-01-01T00:00:00Z", "stage_change_time": changed}


STAGES = [{"id": 2, "name": "Offer made", "pipeline_id": 1, "order_nr": 2},
          {"id": 1, "name": "New seller lead", "pipeline_id": 1, "order_nr": 1}]
DEALS = [deal(10, 1, done=0, undone=0, changed=None), deal(11, 1), deal(12, 2, undone=0, changed="2026-01-12T00:00:00Z"),
         deal(13, 2, status="won"), deal(14, 2, status="lost"), deal(15, 2, status="lost")]


class StandIn(BaseHTTPRequestHandler):
    seen = []
    repeat_cursor = False

    def do_GET(self):
        parts = urllib.parse.urlsplit(self.path)
        query = dict(urllib.parse.parse_qsl(parts.query))
        type(self).seen.append((parts.path, query, self.headers.get("x-api-token")))
        items = STAGES if parts.path == "/api/v2/stages" else DEALS
        start = int(query.get("cursor", 0))
        end = start + 4
        cursor = str(end) if end < len(items) else None
        if type(self).repeat_cursor:
            cursor = "0"
        body = json.dumps({"success": True, "data": items[start:end], "additional_data": {"next_cursor": cursor}})
        self.send_response(200)
        self.end_headers()
        self.wfile.write(body.encode())

    def log_message(self, *args):
        pass


class ReportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), StandIn)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = "http://127.0.0.1:%d/api/v2" % cls.server.server_port

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        StandIn.seen = []
        StandIn.repeat_cursor = False

    def test_reads_every_page_and_sends_the_token_in_the_header(self):
        deals = report.fetch_all("/deals", {"include_fields": report.COUNT_FIELDS}, "tok", self.base)
        self.assertEqual([d["id"] for d in deals], [10, 11, 12, 13, 14, 15])
        self.assertEqual(len(StandIn.seen), 2)
        self.assertEqual({token for _, _, token in StandIn.seen}, {"tok"})
        self.assertNotIn("api_token", StandIn.seen[0][1])

    def test_a_repeated_cursor_stops_instead_of_looping(self):
        StandIn.repeat_cursor = True
        with self.assertRaises(RuntimeError):
            report.fetch_all("/deals", {}, "tok", self.base)

    def test_counts_by_stage_in_pipeline_order(self):
        result = report.build_report(DEALS, STAGES, NOW)
        first, second = result["stages"]
        self.assertEqual((first["stage"], first["open"], first["never_contacted"], first["no_next_step"]),
                         ("New seller lead", 2, 1, 1))
        self.assertEqual([d["id"] for d in first["stalled"]], [10])
        self.assertEqual((second["open"], second["never_contacted"], second["no_next_step"]), (1, 0, 1))
        self.assertEqual([(d["id"], d["days"]) for d in second["stalled"]], [(12, 8)])
        self.assertEqual((result["won"], result["lost"], result["win_rate"]), (1, 2, 0.333))

    def test_seven_days_is_not_yet_stalled(self):
        rows = report.build_report([deal(1, 1, changed="2026-01-13T00:00:00Z")], STAGES, NOW)["stages"]
        self.assertEqual(rows[0]["stalled"], [])

    def test_a_missing_activity_count_is_an_error_not_a_zero(self):
        broken = deal(1, 1)
        del broken["done_activities_count"]
        with self.assertRaises(KeyError):
            report.build_report([broken], STAGES, NOW)

    def test_an_unknown_stage_is_an_error(self):
        with self.assertRaises(RuntimeError):
            report.build_report([deal(1, 99)], STAGES, NOW)


if __name__ == "__main__":
    unittest.main()
