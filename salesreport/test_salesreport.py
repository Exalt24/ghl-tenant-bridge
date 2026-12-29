"""Hand-worked mornings, one rule per test, plus the reader against a stand-in HighLevel."""
import json
import threading
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import pytest

import ghl
import metrics
import report
import sample

PERTH = timezone(timedelta(hours=8))
NOW = datetime(2026, 11, 18, 8, 0, tzinfo=PERTH)          # a Wednesday; activity day is Tuesday the 17th
MONDAY = datetime(2026, 11, 16, 8, 0, tzinfo=PERTH)


def at(day, hour=10):
    return datetime(2026, 11, day, hour, tzinfo=PERTH).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def contact(cid, added=17, **extra):
    return {"id": cid, "firstName": cid, "lastName": "x", "type": "lead", "assignedTo": "u1", "phone": "+61400000" + cid[-1] * 3,
            "email": cid + "@example.com", "source": "Website", "dnd": False, "dateAdded": at(added), **extra}


def touch(cid, day, kind="TYPE_CALL", hour=11, **extra):
    return {"contactId": cid, "dateAdded": at(day, hour), "direction": "outbound", "messageType": kind, "userId": "u1", **extra}


def deal(oid, cid, status="open", stage="s0", moved=17, value=10000, fields=(), assigned="u1"):
    return {"id": oid, "contactId": cid, "assignedTo": assigned, "status": status, "pipelineStageId": stage,
            "monetaryValue": value, "createdAt": at(moved), "lastStageChangeAt": at(moved), "lastStatusChangeAt": at(moved),
            "customFields": list(fields)}


RULES = metrics.Rules(kw_field="kw", kwh_field="kwh", lost_reason_field="why", quote_date_field="qd",
                      targets={"u1": 100000}, commission_percent={"u1": "2.5"})


def data(contacts=(), opportunities=(), tasks=(), messages=()):
    return {"users": [{"id": "u1", "name": "A"}],
            "pipelines": [{"stages": [{"id": "s0", "name": "New lead"}, {"id": "s3", "name": "Quote sent"}]}],
            "contacts": list(contacts), "opportunities": list(opportunities), "tasks": list(tasks), "messages": list(messages)}


def person(d, now=NOW, rules=RULES):
    return metrics.build(d, rules, now)["people"][0]


def lists(d, now=NOW, rules=RULES):
    return metrics.build(d, rules, now)["lists"]


def test_an_automatic_timeline_entry_is_not_contact():
    d = data([contact("c1")], messages=[touch("c1", 17, "TYPE_ACTIVITY_OPPORTUNITY")])
    row = person(d)
    assert (row["new_leads"], row["contacted"], row["outstanding"]) == (1, 0, 1)


def test_a_failed_text_and_an_inbound_message_are_not_contact():
    d = data([contact("c1")], messages=[touch("c1", 17, "TYPE_SMS", status="failed"), touch("c1", 17, "TYPE_CALL", direction="inbound")])
    assert person(d)["outstanding"] == 1
    assert person(d)["calls"] == 0


def test_first_call_is_contact_and_a_second_is_a_follow_up():
    d = data([contact("c1")], messages=[touch("c1", 17, hour=10), touch("c1", 17, hour=15)])
    row = person(d)
    assert (row["contacted"], row["outstanding"], row["calls"], row["follow_ups"]) == (1, 0, 2, 1)


def test_weekend_activity_belongs_to_monday_morning():
    d = data([contact("c1", added=14)], messages=[touch("c1", 14)])      # Saturday
    row = person(d, now=MONDAY)
    assert (row["new_leads"], row["calls"]) == (1, 1)
    assert metrics.build(d, RULES, MONDAY)["activity_from"].day == 13


def test_a_closed_deal_is_never_an_uncontacted_lead():
    d = data([contact("c1")], [deal("o1", "c1", status="won")])
    assert person(d)["outstanding"] == 0


def test_an_overdue_task_counts_and_a_done_or_future_one_does_not():
    tasks = [{"contactId": "c1", "assignedTo": "u1", "dueDate": at(16), "completed": False, "title": "call"},
             {"contactId": "c1", "assignedTo": "u1", "dueDate": at(16), "completed": True},
             {"contactId": "c1", "assignedTo": "u1", "dueDate": at(19), "completed": False}]
    d = data([contact("c1")], tasks=tasks)
    assert person(d)["overdue"] == 1
    assert lists(d)["overdue"][0]["days_overdue"] == 2


def test_a_quote_is_not_followed_up_only_after_three_quiet_days():
    quoted = [{"id": "qd", "fieldValue": at(12)}]
    d = data([contact("c1", added=10)], [deal("o1", "c1", stage="s3", moved=12, fields=quoted)], messages=[touch("c1", 11)])
    assert person(d)["quotes_not_followed"] == 1
    d["messages"].append(touch("c1", 13))
    assert person(d)["quotes_not_followed"] == 0
    fresh = data([contact("c1")], [deal("o1", "c1", stage="s3", moved=17)], messages=[touch("c1", 17, hour=9)])
    assert (person(fresh)["quotes_not_followed"], person(fresh)["quotes_sent"]) == (0, 1)


def test_month_to_date_sales_kw_conversion_target_and_commission():
    fields = [{"id": "kw", "fieldValue": 6.6}, {"id": "kwh", "fieldValue": "13.5"}]
    deals = [deal("o1", "c1", "won", moved=10, value=20000, fields=fields),
             deal("o2", "c2", "lost", moved=11),
             deal("o3", "c3", "won", moved=1, value=5000, fields=[{"id": "kw", "fieldValue": 5}])]
    old = deal("o4", "c4", "won", value=9999)
    old["lastStatusChangeAt"] = "2026-10-20T02:00:00.000Z"
    d = data([contact(f"c{n}", added=2) for n in range(1, 5)], deals + [old])
    row = person(d)
    assert (row["won_month"], row["value_month"], row["conversion_percent"]) == (2, 25000, 67)
    assert (row["kw_month"], row["kwh_month"]) == (Decimal("11.6"), Decimal("13.5"))
    assert (row["target_percent"], row["commission"]) == (25, Decimal("625.00"))
    assert lists(d)["lost"][0]["reason"] == "No reason recorded"


def test_a_won_deal_with_no_size_is_listed_as_incomplete():
    d = data([contact("c1")], [deal("o1", "c1", "won")])
    assert any(row["record"].startswith("Won:") and "kW" in row["missing"] for row in lists(d)["incomplete"])


def test_a_size_typed_as_words_is_missing_not_zero():
    assert metrics.number("six") is None
    assert metrics.number("-4") is None
    assert metrics.number("13,5") == Decimal("135")


def test_duplicates_match_local_and_international_phone_and_chain_through_email():
    a = contact("c1", phone="+61412345678", email="a@example.com")
    b = contact("c2", phone="0412 345 678", email="b@example.com")
    c = contact("c3", phone=None, email="B@example.com")
    other = contact("c4", phone="+61499999999")
    groups = metrics.duplicate_groups([a, b, c, other])
    assert [sorted(x["id"] for x in g) for g in groups] == [["c1", "c2", "c3"]]


def test_old_quiet_leads_are_offered_for_reactivation_but_not_won_or_do_not_call():
    old = "2026-08-01T02:00:00.000Z"
    people = [contact("c1", dateAdded=old), contact("c2", dateAdded=old, dnd=True), contact("c3", dateAdded=old)]
    d = data(people, [deal("o1", "c3", "won", moved=2)])
    assert [r["lead"] for r in lists(d)["reactivate"]] == ["c1 x"]


def test_the_sentence_for_the_meeting():
    quoted = [{"id": "qd", "fieldValue": at(10)}]
    d = data([contact("c1"), contact("c2", added=9)], [deal("o1", "c2", stage="s3", moved=10, fields=quoted)],
             [{"contactId": "c2", "assignedTo": "u1", "dueDate": at(12), "completed": False}], [touch("c2", 9)])
    assert metrics.build(d, RULES, NOW)["problems"][0] == \
        "A has 1 lead that hasn't been contacted, 1 overdue follow-up and 1 quote that hasn't been followed up."


def test_the_page_escapes_a_hostile_lead_name_and_the_workbook_keeps_a_formula_as_text(tmp_path):
    from openpyxl import load_workbook
    bad = contact("c1", firstName="<script>x</script>", lastName="")
    formula = contact("c2", firstName="=HYPERLINK(1)", lastName="")
    d = data([bad, formula])
    built, week = metrics.build(d, RULES, NOW), metrics.week(d, RULES, NOW)
    page = report.render_html(built, week, "Co", "")
    assert "<script>x" not in page and "&lt;script&gt;" in page
    report.write_workbook(built, week, tmp_path / "w.xlsx")
    cells = [c for row in load_workbook(tmp_path / "w.xlsx")["Not contacted"].iter_rows() for c in row if str(c.value).startswith("=")]
    assert cells and all(c.data_type == "s" for c in cells)


def test_the_sample_run_is_the_same_twice():
    first = metrics.build(sample.build(), sample.rules(), sample.SAMPLE_NOW)
    again = metrics.build(sample.build(), sample.rules(), sample.SAMPLE_NOW)
    assert first["problems"] == again["problems"] and len(first["people"]) == 3


class StandIn(BaseHTTPRequestHandler):
    """Answers in the shapes a HighLevel developer sandbox gave on 2026-12-30."""
    seen, throttle = [], 0

    def log_message(self, *args):
        pass

    def send(self, body, status=200):
        payload = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        url = urlparse(self.path)
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        type(self).seen.append((self.command, url.path, query, self.headers.get("Version")))
        if self.headers.get("Authorization") != "Bearer good":
            return self.send({"message": "Unauthorized"}, 401)
        if url.path == "/users/":
            if type(self).throttle:
                type(self).throttle -= 1
                return self.send({"message": "Too many"}, 429)
            return self.send({"users": [{"id": "u1", "name": "A"}]})
        if url.path == "/opportunities/pipelines":
            return self.send({"pipelines": []})
        if url.path == "/contacts/":
            start = int(query.get("startAfter", 0))
            rows = [{"id": f"c{n}"} for n in range(start, min(start + 100, 150))]
            return self.send({"contacts": rows, "meta": {"startAfter": start + 100, "startAfterId": rows[-1]["id"]}})
        if url.path == "/opportunities/search":
            return self.send({"opportunities": [{"id": "o1", "status": "won", "customFields": []}], "meta": {}})
        if url.path == "/opportunities/o1":
            return self.send({"opportunity": {"id": "o1", "customFields": [{"id": "kw", "fieldValue": 6.6}]}})
        if url.path.endswith("/tasks"):
            return self.send({"tasks": [{"id": "t1"}] if url.path == "/contacts/c0/tasks" else []})
        if url.path == "/conversations/search":
            return self.send({"conversations": [{"id": "v-" + query["contactId"]}] if query["contactId"] == "c0" else []})
        if url.path == "/conversations/v-c0/messages":
            second = "lastMessageId" in query
            return self.send({"messages": {"lastMessageId": "m2" if second else "m1", "nextPage": not second,
                                           "messages": [{"id": "m2" if second else "m1"}]}})
        return self.send({}, 404)


@pytest.fixture
def server():
    StandIn.seen, StandIn.throttle = [], 0
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), StandIn)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_port}"
    httpd.shutdown()


def client(base, token="good"):
    return ghl.Client(token, "loc", base=base, gap=0, sleep=lambda s: None)


def test_the_reader_pages_reads_detail_and_only_ever_gets(server):
    got = client(server).pull()
    assert len(got["contacts"]) == 150
    assert got["opportunities"][0]["customFields"] == [{"id": "kw", "fieldValue": 6.6}]
    assert [t["contactId"] for t in got["tasks"]] == ["c0"]
    assert [m["id"] for m in got["messages"]] == ["m1", "m2"]
    assert {method for method, *_ in StandIn.seen} == {"GET"}
    versions = {path.split("/")[1]: version for _, path, _, version in StandIn.seen}
    assert versions["conversations"] == "2021-04-15" and versions["contacts"] == "2021-07-28"


def test_a_throttled_call_is_retried_and_a_refused_token_stops(server):
    StandIn.throttle = 2
    assert client(server).users()[0]["id"] == "u1"
    with pytest.raises(ghl.GhlError) as refused:
        client(server, "bad").users()
    assert refused.value.status == 401
