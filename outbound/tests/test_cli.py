"""The command line end to end against the stand-in servers: every subcommand, its exit code and its output."""

from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest

from outbound.cli import main

CONTRACTS = Path(__file__).resolve().parent.parent / "contracts"


@pytest.fixture
def cfg_env(monkeypatch, env):
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("OUTBOUND_LIVE", raising=False)


def write(path, text):
    path.write_text(text, encoding="utf-8")
    return str(path)


def config(tmp_path, mv=None, instantly=None, ghl=None, **extra):
    raw = {"paths": {"suppression": str(tmp_path / "sup.txt"), "ledger": str(tmp_path / "routed.db")}, **extra}
    if mv:
        raw["verifier"] = {"vendor": "millionverifier", "api_key_env": "MV_KEY", "base_url": mv.base}
    if instantly:
        raw["instantly"] = {"api_key_env": "INSTANTLY_KEY", "base_url": instantly.base + "/api/v2"}
    if ghl:
        raw["highlevel"] = {"token_env": "GHL_TOKEN", "location_id_env": "GHL_LOCATION", "pipeline_id_env": "GHL_PIPELINE", "stage_id_env": "GHL_STAGE", "base_url": ghl.base}
    return write(tmp_path / "config.json", json.dumps(raw))


def test_clean_writes_the_kept_file_the_dropped_file_and_a_count_per_reason(tmp_path, capsys):
    src = write(tmp_path / "in.csv", "email,name\nann@acme.com,Ann\nANN@acme.com,Dup\nbad,B\ninfo@acme.com,Role\nx@mailinator.com,D\nsup@acme.com,S\n")
    sup = write(tmp_path / "sup.txt", "sup@acme.com\n")
    code = main(["clean", src, str(tmp_path / "out.csv"), "--dropped", str(tmp_path / "dropped.csv"), "--report-csv", str(tmp_path / "rep.csv"), "--suppression", sup])
    out = capsys.readouterr().out
    assert code == 0 and "duplicate" in out and "suppressed" in out
    assert (tmp_path / "out.csv").read_text(encoding="utf-8").splitlines() == ["email,name", "ann@acme.com,Ann"]
    reasons = [row["reason"] for row in csv.DictReader((tmp_path / "dropped.csv").open(encoding="utf-8"))]
    assert reasons == ["duplicate", "syntax", "role_account", "disposable_domain", "suppressed"]
    assert "dropped_suppressed,1" in (tmp_path / "rep.csv").read_text(encoding="utf-8")


def test_verify_adds_the_verdict_columns_and_prints_the_counts(tmp_path, capsys, cfg_env, mv):
    mv.world["b@acme.com"] = {"result": "catch_all"}
    mv.world["c@acme.com"] = {"result": "invalid"}
    src = write(tmp_path / "in.csv", "email\na@acme.com\nb@acme.com\nc@acme.com\n")
    code = main(["--config", config(tmp_path, mv=mv), "verify", src, str(tmp_path / "v.csv")])
    out = capsys.readouterr().out
    assert code == 0 and "valid         1" in out and "risky         1" in out and "invalid       1" in out and "errors        0" in out
    rows = list(csv.DictReader((tmp_path / "v.csv").open(encoding="utf-8")))
    assert [(r["email"], r["verdict"], r["vendor_result"]) for r in rows] == [("a@acme.com", "valid", "ok"), ("b@acme.com", "risky", "catch_all"), ("c@acme.com", "invalid", "invalid")]


def test_verify_refuses_a_list_over_the_cap_with_exit_2_and_sends_nothing(tmp_path, capsys, cfg_env, mv):
    src = write(tmp_path / "in.csv", "email\n" + "\n".join(f"u{i}@acme.com" for i in range(201)) + "\n")
    assert main(["--config", config(tmp_path, mv=mv), "verify", src, str(tmp_path / "v.csv")]) == 2
    assert "bulk" in capsys.readouterr().err and mv.calls() == []


def test_upload_creates_a_list_and_adds_in_batches_and_exits_1_when_a_batch_was_rejected(tmp_path, capsys, cfg_env, instantly_fake):
    src = write(tmp_path / "in.csv", "email,first_name\n" + "\n".join(f"u{i}@acme.com,U{i}" for i in range(25)) + "\n")
    code = main(["--config", config(tmp_path, instantly=instantly_fake), "upload", src, "--new-list", "Q1", "--batch-size", "10"])
    out = capsys.readouterr().out
    assert code == 0 and "created list" in out and "uploaded 25 of 25" in out and out.count("batch ") == 3
    instantly_fake.reset()
    instantly_fake.queue("ok", "400", "ok")
    code = main(["--config", config(tmp_path, instantly=instantly_fake), "upload", src, "--list-id", "L1", "--batch-size", "10"])
    out = capsys.readouterr().out
    assert code == 1 and "error=bad_request" in out and "uploaded 15 of 25" in out


def test_dns_check_exits_0_for_a_healthy_zone_and_1_with_the_findings_for_a_broken_one(tmp_path, capsys):
    from .test_dns_check import zone

    healthy = write(tmp_path / "ok.json", json.dumps(zone()))
    assert main(["dns-check", "acme.com", "--records", healthy]) == 0
    assert "0 failure(s), 0 warning(s)" in capsys.readouterr().out
    broken = zone(**{"acme.com|TXT": ['"v=spf1 +all"'], "_dmarc.acme.com|TXT": ['"v=DMARC1; p=none; rua=mailto:a@acme.com"']})
    assert main(["dns-check", "acme.com", "--records", write(tmp_path / "bad.json", json.dumps(broken))]) == 1
    out = capsys.readouterr().out
    assert "FAIL  SPF_ENDS" in out and "WARN  DMARC_P_NONE" in out and "1 failure(s), 1 warning(s)" in out
    assert main(["dns-check", "acme.com", "--records", healthy, "--selectors", "nope"]) == 1
    assert main(["dns-check", "acme.com"]) == 2


def test_warmup_prints_the_ramp_and_the_ceiling(capsys):
    assert main(["warmup", "--days", "4", "--inboxes", "2", "--limit", "12"]) == 0
    out = capsys.readouterr().out
    assert "   3         12           24" in out and "ceiling 12 a day per inbox, reached on day 3" in out


def test_report_from_a_saved_answer_alerts_exits_1_and_writes_both_files(tmp_path, capsys):
    analytics = write(tmp_path / "a.json", (CONTRACTS / "instantly" / "campaigns_analytics.doc.json").read_text(encoding="utf-8"))
    code = main(["report", "--analytics", analytics, "--start", "2026-12-07", "--end", "2026-12-13", "--text-out", str(tmp_path / "r.txt"), "--csv-out", str(tmp_path / "r.csv")])
    out = capsys.readouterr().out
    assert code == 1 and "Weekly cold email report, 2026-12-07 to 2026-12-13" in out and "BOUNCE ALERT My Test Campaign: 4.2%" in out
    assert (tmp_path / "r.txt").read_text(encoding="utf-8") == out and "My Test Campaign,Active,1200,5000,50,4.17,280,23.33,10" in (tmp_path / "r.csv").read_text(encoding="utf-8")
    assert main(["report", "--analytics", analytics, "--threshold", "5"]) == 0


def test_report_live_reads_analytics_from_instantly(tmp_path, capsys, cfg_env, instantly_fake):
    instantly_fake.analytics = json.loads((CONTRACTS / "instantly" / "campaigns_analytics.doc.json").read_text(encoding="utf-8"))
    assert main(["--config", config(tmp_path, instantly=instantly_fake), "report", "--start", "2026-12-07", "--end", "2026-12-13"]) == 1
    q = instantly_fake.calls("/api/v2/campaigns/analytics")[0]["query"]
    assert q["start_date"] == ["2026-12-07"] and "My Test Campaign" in capsys.readouterr().out


def replies_file(tmp_path):
    base = json.loads((CONTRACTS / "instantly" / "emails_list.doc.json").read_text(encoding="utf-8"))["items"][0]
    def item(i, text, lead):
        return {**base, "id": f"e{i}", "lead": lead, "body": {"text": text}, "i_status": None}
    items = [item(1, "Yes, tell me more", "ann@acme.com"), item(2, "Please unsubscribe me", "bob@acme.com"), item(3, "Not interested", "cy@acme.com")]
    return write(tmp_path / "replies.json", json.dumps({"items": items}))


def test_triage_routes_interested_to_highlevel_unsubscribes_to_the_suppression_file_and_a_rerun_does_nothing(tmp_path, capsys, cfg_env, ghl_fake):
    cfg, replies = config(tmp_path, ghl=ghl_fake), replies_file(tmp_path)
    assert main(["--config", cfg, "triage", "--replies", replies]) == 0
    out = capsys.readouterr().out
    assert "replies 3: interested 1, not_interested 1, unsubscribe 1" in out and "opportunities created 1" in out and "suppressed 1" in out
    assert list(ghl_fake.contacts) == ["ann@acme.com"] and (tmp_path / "sup.txt").read_text(encoding="utf-8") == "bob@acme.com\n"
    effects = ghl_fake.effects
    assert main(["--config", cfg, "triage", "--replies", replies]) == 0
    assert "already done 3" in capsys.readouterr().out and ghl_fake.effects == effects


def test_triage_reads_the_unibox_live_and_can_run_without_highlevel(tmp_path, capsys, cfg_env, instantly_fake):
    instantly_fake.emails = json.loads((CONTRACTS / "instantly" / "emails_list.doc.json").read_text(encoding="utf-8"))["items"]
    assert main(["--config", config(tmp_path, instantly=instantly_fake), "triage", "--no-highlevel"]) == 0
    assert "replies 1: interested 1" in capsys.readouterr().out


def test_a_literal_secret_in_the_config_exits_2_and_the_message_never_holds_the_value(tmp_path, capsys):
    cfg = write(tmp_path / "c.json", json.dumps({"instantly": {"api_key_env": "X_KEY", "api_key": "sk-REALSECRET123"}}))
    assert main(["--config", cfg, "report"]) == 2
    err = capsys.readouterr().err
    assert "REALSECRET123" not in err and "api_key" in err


def test_a_missing_environment_variable_exits_2_naming_the_variable(tmp_path, capsys, monkeypatch, mv):
    monkeypatch.delenv("MV_KEY", raising=False)
    src = write(tmp_path / "in.csv", "email\na@acme.com\n")
    assert main(["--config", config(tmp_path, mv=mv), "verify", src, str(tmp_path / "v.csv")]) == 2
    assert "MV_KEY" in capsys.readouterr().err


def test_the_whole_pipeline_clean_then_verify_then_upload_sends_only_good_rows(tmp_path, capsys, cfg_env, mv, instantly_fake):
    src = write(tmp_path / "raw.csv", "email,first_name\nann@acme.com,Ann\nANN+x@acme.com,Dup\nbad,B\ninfo@acme.com,Role\nbo@beta.io,Bo\ncy@gamma.co,Cy\n")
    mv.world["cy@gamma.co"] = {"result": "invalid"}
    cfg = config(tmp_path, mv=mv, instantly=instantly_fake)
    assert main(["--config", cfg, "clean", src, str(tmp_path / "clean.csv")]) == 0
    assert main(["--config", cfg, "verify", str(tmp_path / "clean.csv"), str(tmp_path / "verified.csv")]) == 0
    rows = list(csv.DictReader((tmp_path / "verified.csv").open(encoding="utf-8")))
    good = [r for r in rows if r["verdict"] == "valid"]
    with (tmp_path / "send.csv").open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["email", "first_name"])
        w.writeheader()
        w.writerows({"email": r["email"], "first_name": r["first_name"]} for r in good)
    capsys.readouterr()
    assert main(["--config", cfg, "upload", str(tmp_path / "send.csv"), "--campaign-id", "C1"]) == 0
    assert sorted(instantly_fake.targets["C1"]) == ["ann@acme.com", "bo@beta.io"]
