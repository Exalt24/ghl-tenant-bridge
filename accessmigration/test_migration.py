"""The migration on the committed export of sample_legacy.mdb, on random messy data, on a real
PostgreSQL, and the CRM push against a stand-in HighLevel on localhost."""
import csv
import json
import os
import random
import threading
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

import migrate
import push_ghl

HERE = Path(__file__).parent
EXPORT = HERE / "export"


def sample():
    return migrate.clean(migrate.read_csv(EXPORT / "Customers.csv"), migrate.read_csv(EXPORT / "Jobs.csv"))


def customer(i, name="Ann Cruz", phone="", email="", created="2025-01-01"):
    return {"CustomerID": str(i), "FullName": name, "Phone": phone, "Email": email, "City": "", "CreatedOn": created}


def job(i, owner=1, status="Complete", amount="10", date="2025-02-01"):
    return {"JobID": str(i), "CustomerID": str(owner), "Service": "Repair", "Status": status,
            "Amount": amount, "JobDate": date}


def test_the_sample_file_accounts_for_every_row():
    result = sample()
    assert [c["legacy_id"] for c in result["customers"]] == [1, 3, 4, 6, 8, 10]
    assert [j["legacy_id"] for j in result["jobs"]] == [101, 102, 103, 104, 106, 107, 108]
    assert {(t, i) for t, i, _ in result["merged"]} == {("Customers", 2), ("Customers", 9)}
    assert {(t, i) for t, i, _ in result["rejected"]} == {
        ("Customers", 5), ("Customers", 7), ("Jobs", 105), ("Jobs", 109), ("Jobs", 110), ("Jobs", 111), ("Jobs", 112)}


def test_findings_agree_with_the_queries_access_itself_answered():
    result = sample()
    for row in migrate.read_csv(EXPORT / "qRepeatedEmails.csv"):
        assert sum(c["email"] == row["EmailKey"] for c in result["customers"]) == 1
    orphans = {int(row["JobID"]) for row in migrate.read_csv(EXPORT / "qJobsWithoutCustomer.csv")}
    assert orphans and orphans <= {i for t, i, _ in result["rejected"] if t == "Jobs"}


def test_a_merged_customers_jobs_follow_the_kept_record():
    jobs = {j["legacy_id"]: j for j in sample()["jobs"]}
    assert jobs[102]["customer_id"] == 1 and jobs[108]["customer_id"] == 8
    assert jobs[102]["status"] == "Complete" and jobs[108]["status"] == "Complete"


@pytest.mark.parametrize("raw, want", [
    ("(415) 555-0134", "+14155550134"), ("415.555.0134", "+14155550134"), ("+1 415 555 0134", "+14155550134"),
    ("555-0147", None), ("", None), ("44 20 7946 0958 12", None)])
def test_phone_key(raw, want):
    assert migrate.phone_key(raw) == want


@pytest.mark.parametrize("raw, want", [
    (" Maria.Santos@Example.com ", "maria.santos@example.com"), ("priya@example", None), ("a b@c.com", None), ("", None)])
def test_email_key(raw, want):
    assert migrate.email_key(raw) == want


def test_names():
    assert migrate.clean_name("  MARIA   SANTOS ") == "Maria Santos"
    assert migrate.clean_name("Lee, Daniel") == "Daniel Lee"
    assert migrate.clean_name("Ian McKay") == "Ian McKay"


def test_the_earliest_copy_is_kept_and_a_later_one_only_fills_gaps():
    rows = [customer(2, phone="4155550134", email="new@example.com", created="2026-01-01"),
            customer(1, phone="4155550134", created="2025-01-01")]
    result = migrate.clean(rows, [])
    assert [(c["legacy_id"], c["email"]) for c in result["customers"]] == [(1, "new@example.com")]


def test_a_row_that_matches_two_customers_is_not_guessed():
    rows = [customer(1, phone="4155550101"), customer(2, email="b@example.com"),
            customer(3, phone="4155550101", email="b@example.com")]
    result = migrate.clean(rows, [])
    assert result["rejected"] == [("Customers", 3, "phone and email belong to two different customers")]


def test_a_dropped_second_number_is_written_down():
    rows = [customer(1, phone="4155550101", email="a@example.com"), customer(2, phone="4155550102", email="a@example.com")]
    assert "+14155550102 is not carried over" in migrate.clean(rows, [])["merged"][0][2]


@pytest.mark.parametrize("bad", [job(5, amount="-1"), job(5, amount="abc"), job(5, amount="NaN"),
                                 job(5, date=""), job(5, status="Lost"), job(5, owner=99)])
def test_a_bad_job_is_rejected_with_a_reason(bad):
    result = migrate.clean([customer(1, phone="4155550101")], [bad])
    assert result["jobs"] == [] and result["rejected"][0][2]


def test_a_lost_row_stops_the_run():
    result = sample()
    result["jobs"].pop()
    with pytest.raises(ValueError, match="Jobs"):
        migrate.reconcile(result)


def random_world(seed):
    pick = random.Random(seed)
    phones = [f"41555501{n:02d}" for n in range(6)] + ["", "555"]
    emails = [f"p{n}@example.com" for n in range(6)] + ["", "broken@"]
    customers = [customer(i, pick.choice(["Ann Cruz", "BEN LIM", ""]), pick.choice(phones), pick.choice(emails),
                          f"2025-01-{pick.randint(1, 28):02d}") for i in range(1, pick.randint(2, 25))]
    jobs = [job(i, pick.randint(1, 30), pick.choice(["Complete", "complted", "??"]), pick.choice(["5", "-5", "", "7.50"]),
                pick.choice(["2025-03-01", ""])) for i in range(1, pick.randint(2, 30))]
    return customers, jobs


def test_random_messy_files_keep_the_target_rules():
    for seed in range(400):
        world = random_world(seed)
        result = migrate.clean(*world)   # reconcile() runs inside and raises on a lost row
        shuffled = [random.Random(seed + 1).sample(table, len(table)) for table in world]
        assert migrate.clean(*shuffled)["customers"] == result["customers"], (seed, "row order changes the outcome")
        for key in ("phone", "email"):
            values = [c[key] for c in result["customers"] if c[key]]
            assert len(values) == len(set(values)), (seed, key)
        ids = {c["legacy_id"] for c in result["customers"]}
        assert all(c["full_name"] and (c["phone"] or c["email"]) for c in result["customers"]), seed
        assert all(j["customer_id"] in ids and j["amount"] >= 0 and j["job_date"] for j in result["jobs"]), seed


def test_the_report_and_import_file(tmp_path):
    openpyxl = pytest.importorskip("openpyxl")
    migrate.write_outputs(sample(), tmp_path)
    book = openpyxl.load_workbook(tmp_path / "migration_report.xlsx")
    assert book["Summary"]["B2"].value == 10 and book["Summary"]["C3"].value == 7
    assert book["Exceptions"].max_row == 1 + 2 + 7
    with open(tmp_path / "crm_contacts.csv", newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == 6 and rows[0]["Phone"] == "+14155550134" and rows[0]["Tags"] == "legacy-import"


def test_postgres_load_is_the_same_after_two_runs():
    url = os.environ.get("DATABASE_URL_TEST")
    if not url:
        if os.environ.get("ACCESS_REQUIRE_PG"):
            pytest.fail("DATABASE_URL_TEST is not set")
        pytest.skip("no PostgreSQL: set DATABASE_URL_TEST")
    psycopg = pytest.importorskip("psycopg")
    with psycopg.connect(url, autocommit=True) as connection:
        connection.execute("DROP TABLE IF EXISTS jobs, customers")
    migrate.load(sample(), url)
    corrected = sample()
    corrected["jobs"][0]["amount"] = Decimal("185")   # fixed in the old file between two runs
    migrate.load(corrected, url)
    with psycopg.connect(url) as connection:
        assert connection.execute("SELECT count(*) FROM customers").fetchone()[0] == 6
        assert connection.execute("SELECT count(*), sum(amount) FROM jobs").fetchone() == (7, Decimal("1840.00"))
        with pytest.raises(psycopg.errors.ForeignKeyViolation):
            connection.execute("INSERT INTO jobs VALUES (999, 42, 'x', 'Complete', 1, '2025-01-01')")


class StandIn(BaseHTTPRequestHandler):
    """The two HighLevel calls the push makes: upsert by email or phone, and read by id."""

    def log_message(self, *args):
        pass

    def answer(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        world = self.server.world
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        world["posts"].append(body)
        if world["busy"]:
            world["busy"] -= 1
            return self.answer(429, {"message": "slow down"})
        key = body.get("email") or body.get("phone")
        new = key not in world["contacts"]
        stored = dict(body, id="c" + str(len(world["contacts"]) + 1) if new else world["contacts"][key]["id"])
        if world["drops_phone"]:
            stored.pop("phone", None)
        world["contacts"][key] = stored
        self.answer(200, {"new": new, "contact": {"id": stored["id"]}})

    def do_GET(self):
        wanted = self.path.rsplit("/", 1)[1]
        for stored in self.server.world["contacts"].values():
            if stored["id"] == wanted:
                return self.answer(200, {"contact": stored})
        self.answer(404, {"message": "not found"})


@pytest.fixture
def highlevel():
    server = ThreadingHTTPServer(("127.0.0.1", 0), StandIn)
    server.world = {"posts": [], "contacts": {}, "busy": 0, "drops_phone": False}
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server.world, f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


def rows():
    return [{key: str(value) for key, value in row.items()} for row in migrate.crm_rows(sample())]


def push(base):
    return push_ghl.push(rows(), "test-token", "loc1", base=base, sleep=lambda _: None)


def test_push_sends_every_contact_once_and_a_second_run_adds_none(highlevel):
    world, base = highlevel
    sent, problems = push(base)
    assert problems == [] and len(sent) == 6 and all(new for _, _, new in sent)
    assert all(post["locationId"] == "loc1" and "" not in post.values() for post in world["posts"])
    again, _ = push(base)
    assert len(world["contacts"]) == 6 and not any(new for _, _, new in again)


def test_a_rate_limit_is_waited_out(highlevel):
    world, base = highlevel
    world["busy"] = 2
    sent, problems = push(base)
    assert len(sent) == 6 and problems == []


def test_a_read_back_that_differs_is_reported(highlevel):
    world, base = highlevel
    world["drops_phone"] = True
    sent, problems = push(base)
    assert [reason for _, reason in problems] == ["read back differs on phone"] * 4 and len(sent) == 2


def test_nothing_is_sent_without_write(highlevel, tmp_path, capsys):
    world, _ = highlevel
    migrate.write_outputs(sample(), tmp_path)
    assert push_ghl.main([str(tmp_path / "crm_contacts.csv")]) == 0
    assert world["posts"] == [] and "would upsert legacy 1" in capsys.readouterr().out
