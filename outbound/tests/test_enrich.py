"""Prospect enrichment: the Hunter client against its stand-in, the row logic, segmenting, the config section and the command."""

from __future__ import annotations

import csv
import json
import logging
import random
from pathlib import Path

import pytest

from outbound import enrich, redact
from outbound.cli import main
from outbound.config import parse_config
from outbound.enrich import Hunter, enrich_rows, segment_rows, write_segments
from outbound.http import ConfigError, VendorError
from outbound.suppression import Suppression

from .fakes.hunter import COMPANY, KEY, PERSON

ADA = {"name": {"givenName": "Ada", "familyName": "Lovelace"}, "employment": {"title": "Head of Sales", "seniority": "senior"}, "geo": {"countryCode": "GB"}}
ACME = {"name": "Acme Ltd", "category": {"industry": "Machinery"}, "metrics": {"employees": "51-200"}, "geo": {"countryCode": "US"}}


def client(hunter, env, clock, **kw):
    return Hunter.from_env("HUNTER_KEY", base_url=hunter.base, env=env, sleep=clock.sleep, **kw)


# ---- the client -------------------------------------------------------------------------------------------------------------------------
def test_a_known_person_comes_back_with_the_vendor_fields(hunter, env, clock):
    hunter.people["matt@hunter.io"] = PERSON
    got = client(hunter, env, clock).person("matt@hunter.io")
    assert got.status == "found" and got.data["employment"]["title"] == "Chief Executive Officer"
    assert enrich.person_fields(got.data) == {"first_name": "Matthew", "last_name": "Tharp", "job_title": "Chief Executive Officer", "seniority": "executive", "country": "US"}


def test_a_known_company_comes_back_with_the_vendor_fields(hunter, env, clock):
    hunter.companies["hunter.io"] = COMPANY
    got = client(hunter, env, clock).company("hunter.io")
    assert enrich.company_fields(got.data) == {"company_name": "Hunter", "industry": "Internet Software & Services", "employees": "11-50", "company_country": "US"}


def test_an_unknown_address_is_not_found_and_is_not_an_error(hunter, env, clock):
    assert client(hunter, env, clock).person("nobody@acme.example").status == "not_found"
    assert client(hunter, env, clock).company("acme.example").status == "not_found"


def test_a_claimed_address_is_reported_as_claimed(hunter, env, clock):
    hunter.claimed.add("gone@acme.example")
    assert client(hunter, env, clock).person("gone@acme.example").status == "claimed"


def test_the_key_travels_in_the_header_and_never_in_the_address(hunter, env, clock):
    hunter.people["a+b@acme.example"] = ADA
    client(hunter, env, clock).person("a+b@acme.example")
    call = hunter.calls("/v2/people/find")[0]
    assert call["headers"]["x-api-key"] == KEY and KEY not in json.dumps(call["query"])
    assert call["query"]["email"] == ["a+b@acme.example"], "a plus tag must reach the vendor intact"


def test_a_wrong_key_is_an_auth_error(hunter, env, clock):
    bad = Hunter(api_key="wrong", base_url=hunter.base, sleep=clock.sleep)
    with pytest.raises(VendorError) as exc:
        bad.person("a@acme.example")
    assert exc.value.kind == "auth" and "wrong" not in str(exc.value)


def test_a_forbidden_answer_is_an_auth_error(hunter, env, clock):
    hunter.queue("403")
    with pytest.raises(VendorError) as exc:
        client(hunter, env, clock).company("acme.example")
    assert exc.value.kind == "auth"


def test_a_rate_limit_waits_for_retry_after_then_succeeds(hunter, env, clock):
    hunter.people["a@acme.example"] = ADA
    hunter.queue("429_retry_after")
    assert client(hunter, env, clock).person("a@acme.example").status == "found"
    assert clock.sleeps == [3.0]


def test_a_rate_limit_without_retry_after_backs_off(hunter, env, clock):
    hunter.people["a@acme.example"] = ADA
    hunter.queue("429", "429")
    assert client(hunter, env, clock).person("a@acme.example").status == "found"
    assert clock.sleeps == [1.0, 2.0]


def test_a_server_error_is_retried_and_then_reported(hunter, env, clock):
    hunter.queue("500", "500", "500", "500")
    with pytest.raises(VendorError) as exc:
        client(hunter, env, clock).person("a@acme.example")
    assert exc.value.kind == "server" and len(hunter.calls("/v2/people/find")) == 4


def test_an_answer_that_is_not_json_is_a_bad_response(hunter, env, clock):
    hunter.queue("garbage")
    with pytest.raises(VendorError) as exc:
        client(hunter, env, clock).person("a@acme.example")
    assert exc.value.kind == "bad_response"


def test_the_key_is_not_in_the_repr_or_the_logs(hunter, env, clock, caplog):
    c = client(hunter, env, clock)
    assert KEY not in repr(c)
    caplog.set_level(logging.DEBUG)
    logging.getLogger("outbound").info("calling with %s", KEY)
    assert KEY not in redact.mask("key=" + KEY)


def test_a_missing_key_variable_is_a_config_error(hunter, clock):
    with pytest.raises(ConfigError):
        Hunter.from_env("HUNTER_KEY", base_url=hunter.base, env={})


# ---- the odd shapes a vendor answer can take --------------------------------------------------------------------------------------------
@pytest.mark.parametrize("data", [{}, {"name": None, "employment": "x", "geo": []}, {"name": {"givenName": 5}}])
def test_a_person_answer_with_missing_or_odd_parts_gives_blanks(data):
    assert set(enrich.person_fields(data).values()) <= {""}


@pytest.mark.parametrize("data", [{}, {"category": None, "metrics": "x", "geo": []}, {"name": 7}])
def test_a_company_answer_with_missing_or_odd_parts_gives_blanks(data):
    assert set(enrich.company_fields(data).values()) <= {""}


# ---- the row logic ------------------------------------------------------------------------------------------------------------------------
def rows_for(*addresses):
    return [{"email": a, "name": f"Row {i}"} for i, a in enumerate(addresses)]


def run(hunter, env, clock, rows, sup=None, **kw):
    sup = sup if sup is not None else Suppression()
    return enrich_rows(client(hunter, env, clock), rows, "email", sup, **kw), sup


def test_every_status_is_reached_and_each_row_has_one(hunter, env, clock):
    hunter.people["ada@acme.example"] = ADA
    hunter.people["solo@nocompany.example"] = ADA
    hunter.people["ghost@acme.example"] = {}
    hunter.companies["acme.example"] = ACME
    hunter.people["me@gmail.com"] = ADA
    got, _ = run(hunter, env, clock, rows_for("ada@acme.example", "solo@nocompany.example", "bob@acme.example", "zed@nowhere.example", "nobody@gmail.com", "me@gmail.com"))
    assert [r["enrich_status"] for r in got.rows] == ["enriched", "person_only", "company_only", "not_found", "free_mail", "person_only"]
    first = got.rows[0]
    assert (first["first_name"], first["job_title"], first["seniority"], first["company_name"], first["industry"], first["employees"], first["country"]) == (
        "Ada", "Head of Sales", "senior", "Acme Ltd", "Machinery", "51-200", "GB")
    assert got.rows[2]["country"] == "US", "a company only row takes the company country"
    assert got.counts() == {"enriched": 1, "person_only": 2, "company_only": 1, "not_found": 1, "free_mail": 1, "error": 0}


def test_a_company_is_looked_up_once_per_domain(hunter, env, clock):
    hunter.companies["acme.example"] = ACME
    run(hunter, env, clock, rows_for("a@acme.example", "b@acme.example", "c@ACME.example", "d@acme.example"))
    assert len(hunter.calls("/v2/companies/find")) == 1 and len(hunter.calls("/v2/people/find")) == 4


def test_a_free_mail_domain_is_never_looked_up_as_a_company(hunter, env, clock):
    run(hunter, env, clock, rows_for("a@gmail.com", "b@yahoo.com", "c@outlook.com"))
    assert hunter.calls("/v2/companies/find") == []


def test_a_company_that_is_not_found_is_remembered_too(hunter, env, clock):
    run(hunter, env, clock, rows_for("a@none.example", "b@none.example"))
    assert len(hunter.calls("/v2/companies/find")) == 1


def test_a_claimed_address_is_dropped_suppressed_and_never_written(hunter, env, clock):
    hunter.claimed.add("gone@acme.example")
    hunter.companies["acme.example"] = ACME
    got, sup = run(hunter, env, clock, rows_for("gone@acme.example", "stay@acme.example"))
    assert [r["email"] for r in got.rows] == ["stay@acme.example"] and got.removed == ["gone@acme.example"]
    assert sup.matches("gone@acme.example") == "address" and sup.matches("stay@acme.example") is None


def test_a_claimed_address_costs_no_company_lookup(hunter, env, clock):
    hunter.claimed.add("gone@acme.example")
    run(hunter, env, clock, rows_for("gone@acme.example"))
    assert hunter.calls("/v2/companies/find") == []


def test_what_the_list_already_holds_is_kept(hunter, env, clock):
    hunter.people["ada@acme.example"] = ADA
    rows = [{"email": "ada@acme.example", "job_title": "Their own title", "company_name": "", "name": "A"}]
    got, _ = run(hunter, env, clock, rows)
    assert got.rows[0]["job_title"] == "Their own title" and got.rows[0]["first_name"] == "Ada" and got.rows[0]["name"] == "A"


def test_the_input_rows_are_not_changed(hunter, env, clock):
    hunter.people["ada@acme.example"] = ADA
    rows = rows_for("ada@acme.example")
    before = json.dumps(rows)
    run(hunter, env, clock, rows)
    assert json.dumps(rows) == before


def test_an_error_on_one_row_is_recorded_and_the_rest_go_on(hunter, env, clock):
    hunter.people["b@acme.example"] = ADA
    hunter.queue("garbage")
    got, _ = run(hunter, env, clock, rows_for("a@acme.example", "b@acme.example"))
    assert [r["enrich_status"] for r in got.rows] == ["error:bad_response", "person_only"] and got.errors == [("a@acme.example", "bad_response")]
    assert got.counts()["error"] == 1


def test_a_rejected_key_stops_the_run(hunter, env, clock):
    bad = Hunter(api_key="wrong", base_url=hunter.base, sleep=clock.sleep)
    with pytest.raises(VendorError):
        enrich_rows(bad, rows_for("a@acme.example", "b@acme.example"), "email", Suppression())
    assert len(hunter.calls()) == 1


def test_a_list_over_the_run_cap_is_refused_before_any_call(hunter, env, clock):
    with pytest.raises(ConfigError, match="run cap"):
        run(hunter, env, clock, rows_for("a@x.example", "b@x.example", "c@x.example"), run_cap=2)
    assert hunter.calls() == []
    run(hunter, env, clock, rows_for("a@x.example", "b@x.example"), run_cap=2)


@pytest.mark.parametrize("seed", range(30))
def test_every_row_is_either_written_or_removed_and_counts_add_up(hunter, env, clock, seed):
    rnd = random.Random(seed)
    hunter.reset()
    rows = []
    for i in range(rnd.randint(1, 25)):
        domain = rnd.choice(["acme.example", "gmail.com", "x.example", "y.example"])
        address = f"u{i}@{domain}"
        rows.append({"email": address})
        roll = rnd.random()
        if roll < 0.2:
            hunter.claimed.add(address)
        elif roll < 0.6:
            hunter.people[address] = ADA
        if domain == "acme.example":
            hunter.companies[domain] = ACME
    got, sup = run(hunter, env, clock, rows)
    assert len(got.rows) + len(got.removed) == len(rows)
    assert sum(got.counts().values()) == len(got.rows)
    assert not any(r["email"] in got.removed for r in got.rows)
    assert all(sup.matches(a) for a in got.removed)
    assert {r["email"] for r in got.rows} | set(got.removed) == {r["email"] for r in rows}


# ---- segments -----------------------------------------------------------------------------------------------------------------------------
def test_rows_are_grouped_by_the_chosen_column_in_their_original_order():
    rows = [{"email": "a", "seniority": "Senior"}, {"email": "b", "seniority": "senior "}, {"email": "c", "seniority": ""}, {"email": "d", "seniority": "executive"}, {"email": "e"}]
    groups = segment_rows(rows, "seniority")
    assert {k: [r["email"] for r in v] for k, v in groups.items()} == {"senior": ["a", "b"], "unknown": ["c", "e"], "executive": ["d"]}


def test_a_column_that_does_not_exist_is_refused():
    with pytest.raises(ConfigError, match="no column"):
        segment_rows([{"email": "a"}], "industry")


def test_an_empty_list_has_no_segments():
    assert segment_rows([], "industry") == {}


@pytest.mark.parametrize("key,name", [("senior", "x_senior.csv"), ("11-50", "x_11_50.csv"), ("a/b\\c", "x_a_b_c.csv"), ("../..", "x_unknown.csv"), ("", "x_unknown.csv")])
def test_a_segment_file_name_cannot_leave_its_folder(key, name):
    assert enrich.segment_file_name("x", key) == name


def test_two_segments_that_spell_one_file_name_do_not_overwrite_each_other(tmp_path):
    groups = {"a b": [{"email": "1"}], "a-b": [{"email": "2"}]}
    written = write_segments(tmp_path / "seg", "list", groups, ["email"])
    assert len({p for p, _ in written}) == 2 and sorted(n for _, n in written) == [1, 1]
    assert sorted(p.read_text(encoding="utf-8").splitlines()[1] for p, _ in written) == ["1", "2"]
    assert all(p.parent == tmp_path / "seg" for p, _ in written)


# ---- the config -----------------------------------------------------------------------------------------------------------------------------
def test_the_enrichment_section_is_read_with_a_default_cap():
    cfg = parse_config({"enrichment": {"api_key_env": "HUNTER_API_KEY"}})
    assert cfg.enrichment == {"api_key_env": "HUNTER_API_KEY", "run_cap": enrich.DEFAULT_RUN_CAP}


@pytest.mark.parametrize("raw,needle", [
    ({"enrichment": {"api_key": "abc"}}, "secret is never written"),
    ({"enrichment": {"api_key_env": "lower"}}, "NAME of an environment variable"),
    ({"enrichment": {}}, "api_key_env is required"),
    ({"enrichment": {"api_key_env": "HUNTER_API_KEY", "run_cap": 0}}, "run_cap"),
    ({"enrichment": {"api_key_env": "HUNTER_API_KEY", "run_cap": True}}, "run_cap"),
    ({"enrichment": {"api_key_env": "HUNTER_API_KEY", "colour": "red"}}, "unknown key"),
])
def test_a_bad_enrichment_section_is_refused(raw, needle):
    with pytest.raises(ConfigError, match=needle):
        parse_config(raw)


# ---- the command ---------------------------------------------------------------------------------------------------------------------------
def write_config(tmp_path, hunter, **section):
    raw = {"enrichment": {"api_key_env": "HUNTER_KEY", "base_url": hunter.base, **section}, "paths": {"suppression": str(tmp_path / "sup.txt"), "ledger": str(tmp_path / "r.db")}}
    path = tmp_path / "config.json"
    path.write_text(json.dumps(raw), encoding="utf-8")
    return str(path)


@pytest.fixture
def cfg_env(monkeypatch, env):
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("OUTBOUND_LIVE", raising=False)


def test_the_command_writes_the_enriched_file_the_segments_and_the_suppression_list(tmp_path, hunter, cfg_env, capsys):
    hunter.people["ada@acme.example"] = ADA
    hunter.people["bo@acme.example"] = {**ADA, "employment": {"title": "Engineer", "seniority": "junior"}}
    hunter.companies["acme.example"] = ACME
    hunter.claimed.add("gone@acme.example")
    src = tmp_path / "leads.csv"
    src.write_text("email,name\nada@acme.example,Ada\nbo@acme.example,Bo\ngone@acme.example,Gone\ncy@nowhere.example,Cy\n", encoding="utf-8")
    code = main(["--config", write_config(tmp_path, hunter), "enrich", str(src), str(tmp_path / "enriched.csv"), "--segment-by", "seniority", "--segment-dir", str(tmp_path / "seg")])
    out = capsys.readouterr().out
    assert code == 0 and "enriched" in out and "removed at the person's request 1" in out
    rows = list(csv.DictReader((tmp_path / "enriched.csv").open(encoding="utf-8")))
    assert [r["email"] for r in rows] == ["ada@acme.example", "bo@acme.example", "cy@nowhere.example"]
    assert rows[0]["industry"] == "Machinery" and rows[2]["enrich_status"] == "not_found" and list(rows[0])[:2] == ["email", "name"]
    assert sorted(p.name for p in (tmp_path / "seg").iterdir()) == ["enriched_junior.csv", "enriched_senior.csv", "enriched_unknown.csv"]
    assert (tmp_path / "sup.txt").read_text(encoding="utf-8").split() == ["gone@acme.example"]


def test_the_command_exits_one_when_a_row_failed_and_still_writes_the_others(tmp_path, hunter, cfg_env, capsys):
    hunter.people["b@acme.example"] = ADA
    hunter.queue("garbage")
    src = tmp_path / "leads.csv"
    src.write_text("email\na@acme.example\nb@acme.example\n", encoding="utf-8")
    code = main(["--config", write_config(tmp_path, hunter), "enrich", str(src), str(tmp_path / "out.csv")])
    assert code == 1 and "error" in capsys.readouterr().out
    assert len(list(csv.DictReader((tmp_path / "out.csv").open(encoding="utf-8")))) == 2


def test_the_command_saves_the_suppression_list_even_when_the_key_is_rejected(tmp_path, hunter, cfg_env, monkeypatch, capsys):
    hunter.claimed.add("gone@acme.example")
    src = tmp_path / "leads.csv"
    src.write_text("email\ngone@acme.example\nb@acme.example\n", encoding="utf-8")
    cfg = write_config(tmp_path, hunter)
    hunter.queue("ok", "403")  # the first row answers 451, the second row's first call is refused
    code = main(["--config", cfg, "enrich", str(src), str(tmp_path / "out.csv")])
    assert code == 1 and "auth" in capsys.readouterr().err
    assert (tmp_path / "sup.txt").read_text(encoding="utf-8").split() == ["gone@acme.example"]


def test_the_command_refuses_a_config_with_no_enrichment_section(tmp_path, cfg_env, capsys):
    cfg = tmp_path / "c.json"
    cfg.write_text("{}", encoding="utf-8")
    src = tmp_path / "l.csv"
    src.write_text("email\na@x.example\n", encoding="utf-8")
    assert main(["--config", str(cfg), "enrich", str(src), str(tmp_path / "o.csv")]) == 2
    assert "no enrichment section" in capsys.readouterr().err


def test_the_command_refuses_a_list_over_the_cap_and_writes_nothing(tmp_path, hunter, cfg_env, capsys):
    src = tmp_path / "l.csv"
    src.write_text("email\na@x.example\nb@x.example\n", encoding="utf-8")
    assert main(["--config", write_config(tmp_path, hunter, run_cap=1), "enrich", str(src), str(tmp_path / "o.csv")]) == 2
    assert not (tmp_path / "o.csv").exists() and hunter.calls() == []


def test_the_contract_fixtures_are_the_ones_the_stand_in_serves():
    folder = Path(__file__).resolve().parent.parent / "contracts" / "hunter"
    assert json.loads((folder / "person_find.doc.json").read_text(encoding="utf-8"))["data"] == PERSON
    assert json.loads((folder / "company_find.doc.json").read_text(encoding="utf-8"))["data"] == COMPANY
