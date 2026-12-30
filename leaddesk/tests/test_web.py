"""The screen, the API, the terminal commands and the HighLevel import, against the real Postgres of conftest."""
import json

import pytest
from fastapi.testclient import TestClient

from leaddesk import __main__ as cli
from leaddesk import desk, highlevel
from leaddesk.web import create_app

AUTH = ("desk", "pw-for-tests")
CSV = "name,company,phone,email\nAna Cruz,Acme,0917 123 4567,ana@example.com\nAgain,Acme,+63 917 123 4567,\n,,,\nNoKey,Acme,,\n"
CONTACTS = [{"firstName": "lia", "lastName": "reyes", "phone": "+639181112222", "email": "lia@example.com", "companyName": "Farm"},
            {"contactName": "no reach"}]


def app_for(url, **extra):
    env = {"DATABASE_URL": url, "LEADDESK_PASSWORD": AUTH[1], **extra}
    pages = [{"contacts": CONTACTS, "meta": {}}]
    return TestClient(create_app(env, fetch=lambda u, t: pages[0]), follow_redirects=True)


def test_nothing_but_health_answers_without_the_password(url):
    client = app_for(url)
    assert client.get("/healthz").json() == {"ok": True}
    for path in ("/", "/leads/1", "/api/due"):
        assert client.get(path).status_code == 401, path
    assert client.get("/", auth=("desk", "wrong")).status_code == 401
    assert client.get("/", headers={"Authorization": "Basic !!!"}).status_code == 401
    assert client.post("/agents", data={"name": "x"}, auth=AUTH, headers={"Origin": "https://evil.example"}).status_code == 403
    assert "x" not in client.get("/", auth=AUTH).text.split("<h2>Team</h2>")[1].split("</p>")[0]


def test_the_app_refuses_to_start_open(url):
    with pytest.raises(RuntimeError):
        create_app({"DATABASE_URL": url})


def test_a_file_goes_in_a_prospect_becomes_a_lead_and_is_worked(url, conn):
    client = app_for(url)
    done = client.post("/import", files={"file": ("farm.csv", CSV, "text/csv")}, auth=AUTH)
    assert "1 new, 1 repeated in the file, 0 already on the desk, 1 with no usable" in done.text
    call = {"caller_phone": "0917 123 4567", "recording_ref": "r-1", "started_at": "2026-12-01T10:00:00+08:00", "duration_s": 61}
    assert client.post("/api/recordings", json=call, auth=AUTH).json()["lead_id"] is None
    pid = conn.execute("select id from prospects").fetchone()[0]
    page = client.post(f"/prospects/{pid}/convert", auth=AUTH)
    assert "Lead made, 1 recording(s) linked" in page.text and "r-1" in page.text
    lead = conn.execute("select id from leads").fetchone()[0]
    ana = conn.execute("select id from agents where name='Ana'").fetchone()[0]
    moved = client.post(f"/leads/{lead}/stage", data={"stage": "contacted"}, auth=AUTH).text
    assert "Stage moved" in moved and '<option>qualified</option><option>lost</option>' in moved
    assert "can not go to won" in client.post(f"/leads/{lead}/stage", data={"stage": "won"}, auth=AUTH,
                                             headers={"Referer": f"http://testserver/leads/{lead}"}).text
    client.post(f"/leads/{lead}/assign", data={"agent_id": ana}, auth=AUTH)
    client.post(f"/leads/{lead}/note", data={"author_id": ana, "body": "<script>x</script>"}, auth=AUTH)
    page = client.post(f"/leads/{lead}/callback", data={"hours": 0, "reason": "quote"}, auth=AUTH).text
    assert "&lt;script&gt;" in page and "<script>x" not in page and "owner Ana" in page
    due = client.get("/api/due", auth=AUTH).json()
    assert [d["lead_id"] for d in due] == [lead]
    client.post(f"/callbacks/{due[0]['id']}/done", auth=AUTH)
    assert client.get("/api/due", auth=AUTH).json() == []
    assert "Ana Cruz" in client.get("/", params={"q": "4567"}, auth=AUTH).text
    assert client.post("/api/recordings", json={**call, "duration_s": -1, "recording_ref": "r-2"}, auth=AUTH).status_code == 422


def test_an_agent_is_added_once(url):
    client = app_for(url)
    assert "Agent added" in client.post("/agents", data={"name": "Cleo"}, auth=AUTH).text
    assert "already an agent called Cleo" in client.post("/agents", data={"name": "Cleo"}, auth=AUTH).text
    assert "needs a name" in client.post("/agents", data={"name": "  "}, auth=AUTH).text


def test_a_big_or_binary_upload_is_refused(url):
    client = app_for(url)
    assert "over 2 MB" in client.post("/import", files={"file": ("a.csv", b"phone\n" + b"1" * 2_000_001)}, auth=AUTH).text
    assert "not UTF-8" in client.post("/import", files={"file": ("a.csv", b"\xff\xfe\x00")}, auth=AUTH).text


def test_highlevel_contacts_come_in_once(url):
    client = app_for(url, HIGHLEVEL_TOKEN="t", HIGHLEVEL_LOCATION_ID="loc")
    assert "Import contacts from HighLevel" in client.get("/", auth=AUTH).text
    first = client.post("/import/highlevel", auth=AUTH).text
    assert "HighLevel: 2 rows: 1 new" in first and "lia reyes" in first
    assert "0 new, 0 repeated in the file, 1 already on the desk" in client.post("/import/highlevel", auth=AUTH).text
    assert "Import contacts from HighLevel" not in app_for(url).get("/", auth=AUTH).text


def test_the_contact_pages_are_followed_by_their_cursor():
    seen = []

    def get(u, token):
        seen.append(u)
        if len(seen) == 1:
            return {"contacts": [{"phone": "1"}] * 100, "meta": {"startAfterId": "abc", "startAfter": 5}}
        return {"contacts": [{"phone": "2"}], "meta": {"startAfterId": "zzz", "startAfter": 6}}

    assert len(highlevel.fetch_contacts("t", "loc", get)) == 101
    assert "startAfterId=abc" in seen[1] and len(seen) == 2


def test_the_terminal_commands(url, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("DATABASE_URL", url)
    assert cli.main(["init"]) == 0 and "already there" in capsys.readouterr().out
    source = tmp_path / "p.csv"
    source.write_text(CSV, encoding="utf-8")
    assert cli.main(["import", str(source)]) == 0 and json.loads(capsys.readouterr().out)["created"] == 1
    assert cli.main(["due"]) == 0 and json.loads(capsys.readouterr().out) == []
    monkeypatch.delenv("HIGHLEVEL_TOKEN", raising=False)
    assert cli.main(["import-highlevel"]) == 2
    assert cli.main(["import", str(tmp_path / "missing.csv")]) == 1
    monkeypatch.delenv("DATABASE_URL")
    assert cli.main(["due"]) == 2


def test_the_schema_is_made_on_an_empty_database(url):
    import psycopg

    with psycopg.connect(url, autocommit=True) as admin:
        admin.execute("drop schema leaddesk cascade")
    assert desk.init_schema(url) is True and desk.init_schema(url) is False
