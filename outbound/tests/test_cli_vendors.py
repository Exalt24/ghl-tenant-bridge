"""The Smartlead and Acquisity commands and the webhook commands end to end against the stand-in servers: output, exit code and what the vendor holds."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import urllib.request
from pathlib import Path

import pytest

from outbound import acquisity
from outbound import webhooks as wh
from outbound.cli import main
from outbound.config import parse_config
from outbound.http import ConfigError

from .fakes.acquisity import WS
from .fakes.smartlead import KEY as SL_KEY
from .test_smartlead import account, load as load_sl

OUTBOUND = Path(__file__).resolve().parent.parent
SL_SECRET = "whsec_" + "c21hcnRsZWFkLXRlc3Qtc2lnbmluZy1rZXktMDAwMSE="
AQ_SECRET = "acq-test-signing-secret-0001"
NOW = 1_800_000_000


@pytest.fixture
def cfg_env(monkeypatch, env):
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("SL_SECRET", SL_SECRET)
    monkeypatch.setenv("AQ_SECRET", AQ_SECRET)
    monkeypatch.delenv("OUTBOUND_LIVE", raising=False)
    monkeypatch.setattr(acquisity, "POLL_START_S", 0.01)  # the command line has no injected clock, so its poll wait is shortened here and nowhere else


def write(path, text):
    path.write_text(text, encoding="utf-8")
    return str(path)


def config(tmp_path, smartlead=None, acquisity=None):
    raw = {"paths": {"suppression": str(tmp_path / "sup.txt"), "ledger": str(tmp_path / "routed.db")}}
    if smartlead:
        raw["smartlead"] = {"api_key_env": "SMARTLEAD_KEY", "base_url": smartlead.base + "/api/v1"}
    if acquisity:
        raw["acquisity"] = {"api_key_env": "ACQUISITY_KEY", "workspace_id_env": "ACQUISITY_WORKSPACE", "base_url": acquisity.base + "/v1"}
    return write(tmp_path / "config.json", json.dumps(raw))


def sequence_file(tmp_path):
    return write(tmp_path / "seq.json", json.dumps({"steps": [{"delay_days": 0, "subject": "Hello", "body": "One line."}, {"delay_days": 2, "subject": "Re: Hello", "body": "Again."}]}))


def leads_file(tmp_path, n=25):
    return write(tmp_path / "leads.csv", "email,first_name\n" + "\n".join(f"u{i}@acme.com,U{i}" for i in range(n)) + "\n")


# ---- smartlead -------------------------------------------------------------------------------------------------------------------------------
def test_smartlead_create_makes_a_draft_with_steps_inboxes_and_leads_and_does_not_start_it(tmp_path, capsys, cfg_env, smartlead_fake):
    smartlead_fake.accounts = [account(1), account(2)]
    code = main(["--config", config(tmp_path, smartlead=smartlead_fake), "smartlead-create", "--name", "Kitchen", "--sequence", sequence_file(tmp_path), "--leads", leads_file(tmp_path), "--account-ids", "1,2", "--batch-size", "10"])
    out = capsys.readouterr().out
    (campaign,) = smartlead_fake.campaigns.values()
    assert code == 0 and "created as a draft" in out and "saved 2 step(s)" in out and "attached 2 inbox(es)" in out and "uploaded 25 of 25" in out and "not started" in out
    assert campaign["status"] == "DRAFTED" and len(campaign["leads"]) == 25 and len(campaign["sequences"]) == 2 and campaign["accounts"] == {1, 2}
    assert smartlead_fake.calls(f"/api/v1/campaigns/{campaign['id']}/status") == []


def test_smartlead_create_starts_only_when_told_to(tmp_path, capsys, cfg_env, smartlead_fake):
    code = main(["--config", config(tmp_path, smartlead=smartlead_fake), "smartlead-create", "--name", "Go", "--sequence", sequence_file(tmp_path), "--start"])
    (campaign,) = smartlead_fake.campaigns.values()
    assert code == 0 and campaign["status"] == "START" and "started" in capsys.readouterr().out


def test_smartlead_create_exits_1_when_a_batch_was_rejected_and_2_for_a_bad_sequence_file_before_any_request(tmp_path, capsys, cfg_env, smartlead_fake):
    smartlead_fake.queue("ok", "ok", "400")
    code = main(["--config", config(tmp_path, smartlead=smartlead_fake), "smartlead-create", "--name", "Partial", "--leads", leads_file(tmp_path), "--batch-size", "10"])
    assert code == 1 and "error=bad_request" in capsys.readouterr().out
    smartlead_fake.reset()
    bad = write(tmp_path / "bad.json", json.dumps({"steps": [{"delay_days": 3, "subject": "s", "body": "b"}]}))
    assert main(["--config", config(tmp_path, smartlead=smartlead_fake), "smartlead-create", "--name", "Bad", "--sequence", bad]) == 2
    assert "first email goes out at once" in capsys.readouterr().err and smartlead_fake.requests == []


def test_smartlead_accounts_prints_the_inboxes_and_exits_1_when_one_connection_fails(tmp_path, capsys, cfg_env, smartlead_fake):
    smartlead_fake.accounts = [account(1), account(2, is_smtp_success=False)]
    code = main(["--config", config(tmp_path, smartlead=smartlead_fake), "smartlead-accounts"])
    out = capsys.readouterr().out
    assert code == 1 and "box1@sending.example" in out and "FAIL" in out and "2 inbox(es), 1 with a failing connection, 100 sends a day in all" in out


def test_smartlead_stats_prints_the_counts(tmp_path, capsys, cfg_env, smartlead_fake):
    cfg = config(tmp_path, smartlead=smartlead_fake)
    main(["--config", cfg, "smartlead-create", "--name", "Stats"])
    (cid,) = smartlead_fake.campaigns
    smartlead_fake.analytics[cid] = {**load_sl("campaign_analytics.doc.json"), "id": cid}
    capsys.readouterr()
    assert main(["--config", cfg, "smartlead-stats", "--campaign-id", str(cid)]) == 0
    assert "sent 1200, opened 540, clicked 60, replied 48, interested 12, bounced 12, unsubscribed 4" in capsys.readouterr().out
    assert main(["--config", cfg, "smartlead-stats", "--campaign-id", "424242"]) == 1


def test_a_missing_section_or_a_missing_key_is_exit_2_with_a_plain_reason(tmp_path, capsys, monkeypatch, smartlead_fake):
    assert main(["--config", config(tmp_path), "smartlead-accounts"]) == 2
    assert "no smartlead section" in capsys.readouterr().err
    monkeypatch.delenv("SMARTLEAD_KEY", raising=False)
    assert main(["--config", config(tmp_path, smartlead=smartlead_fake), "smartlead-accounts"]) == 2
    assert "SMARTLEAD_KEY" in capsys.readouterr().err


def test_a_wrong_key_is_exit_1_and_the_key_is_not_printed(tmp_path, capsys, cfg_env, monkeypatch, smartlead_fake):
    monkeypatch.setenv("SMARTLEAD_KEY", "wrong-key-value")
    assert main(["--config", config(tmp_path, smartlead=smartlead_fake), "smartlead-accounts"]) == 1
    captured = capsys.readouterr()
    assert "wrong-key-value" not in captured.out + captured.err and "auth" in captured.err


# ---- acquisity -------------------------------------------------------------------------------------------------------------------------------
def test_acquisity_create_makes_a_draft_fills_it_and_reports_readiness_without_launching(tmp_path, capsys, cfg_env, acquisity_fake):
    code = main(["--config", config(tmp_path, acquisity=acquisity_fake), "acquisity-create", "--name", "Kitchen", "--sequence", sequence_file(tmp_path), "--leads", leads_file(tmp_path), "--batch-size", "10"])
    out = capsys.readouterr().out
    (campaign,) = acquisity_fake.campaigns.values()
    assert code == 0 and "created as a draft" in out and "saved 2 step(s)" in out and "ready to launch" in out and "never launches" in out
    assert campaign["status"] == "draft" and len(campaign["leads"]) == 25 and not any(r["path"].endswith("/launch") for r in acquisity_fake.requests)


def test_acquisity_create_names_what_is_missing(tmp_path, capsys, cfg_env, acquisity_fake):
    assert main(["--config", config(tmp_path, acquisity=acquisity_fake), "acquisity-create", "--name", "Empty"]) == 0
    assert "not ready, missing: leads_missing, sequence_missing" in capsys.readouterr().out


def test_acquisity_create_on_a_workspace_with_no_sending_is_exit_1_with_the_code(tmp_path, capsys, cfg_env, acquisity_fake):
    acquisity_fake.sending_ready = False
    assert main(["--config", config(tmp_path, acquisity=acquisity_fake), "acquisity-create", "--name", "Nope"]) == 1
    assert "failed_precondition" in capsys.readouterr().err


def test_acquisity_stats_prints_the_numbers(tmp_path, capsys, cfg_env, acquisity_fake):
    cfg = config(tmp_path, acquisity=acquisity_fake)
    main(["--config", cfg, "acquisity-create", "--name", "Stats"])
    (cid,) = acquisity_fake.campaigns
    acquisity_fake.metrics[cid] = json.loads((OUTBOUND / "contracts" / "acquisity" / "campaign_metrics.doc.json").read_text(encoding="utf-8"))
    capsys.readouterr()
    assert main(["--config", cfg, "acquisity-stats", "--campaign-id", cid]) == 0
    assert "sent 1200, replies 48 (40 unique), bounced 12, meetings 4, open rate 45.0%, reply rate 3.3%, bounce rate 1.0%" in capsys.readouterr().out


# ---- config ----------------------------------------------------------------------------------------------------------------------------------
def test_the_new_config_sections_take_names_of_variables_and_refuse_a_literal_secret_or_an_unknown_key():
    ok = parse_config({"smartlead": {"api_key_env": "SMARTLEAD_API_KEY"}, "acquisity": {"api_key_env": "ACQ_KEY", "workspace_id_env": "ACQ_WS"}})
    assert ok.smartlead["api_key_env"] == "SMARTLEAD_API_KEY" and ok.acquisity["workspace_id_env"] == "ACQ_WS"
    for bad in (
        {"smartlead": {"api_key": "abc"}}, {"smartlead": {"api_key_env": "lowercase"}}, {"smartlead": {}}, {"smartlead": {"api_key_env": "SL_KEY", "extra": 1}},
        {"acquisity": {"api_key_env": "ACQ_KEY"}}, {"acquisity": {"api_key_env": "ACQ_KEY", "workspace_id_env": "a-b"}}, {"acquisity": {"api_key_env": "ACQ_KEY", "workspace_id_env": "ACQ_WS", "token": "x"}},
        {"acquisity": {"workspace_id_env": "ACQ_WS"}},
    ):
        with pytest.raises(ConfigError):
            parse_config(bad)


# ---- webhook commands ------------------------------------------------------------------------------------------------------------------------
def delivery_files(tmp_path, vendor, payload, ts=NOW):
    raw = json.dumps(payload).encode()
    headers = wh.sign_smartlead(SL_SECRET, "msg_1", ts, raw) if vendor == "smartlead" else wh.sign_acquisity(AQ_SECRET, ts, raw)
    (tmp_path / "body.json").write_bytes(raw)
    return str(tmp_path / "body.json"), write(tmp_path / "headers.json", json.dumps(headers))


def test_webhook_event_replays_a_saved_delivery_at_its_own_time_and_acts_on_it_once(tmp_path, capsys, cfg_env):
    payload = load_sl("webhook_lead_unsubscribed.doc.json")
    body, headers = delivery_files(tmp_path, "smartlead", payload)
    cfg = config(tmp_path)
    args = ["--config", cfg, "webhook-event", "--vendor", "smartlead", "--secret-env", "SL_SECRET", "--payload", body, "--headers", headers, "--no-highlevel"]
    assert main(args + ["--at", str(NOW + 10)]) == 0
    assert '200 {"ok": true, "suppressed": true}' in capsys.readouterr().out
    assert (tmp_path / "sup.txt").read_text(encoding="utf-8").splitlines() == ["owner@example.com"]
    assert main(args + ["--at", str(NOW + 20)]) == 0 and '"suppressed": false' in capsys.readouterr().out


def test_webhook_event_refuses_a_delivery_that_is_too_old_for_the_clock_and_one_with_a_wrong_secret(tmp_path, capsys, cfg_env, monkeypatch):
    body, headers = delivery_files(tmp_path, "smartlead", load_sl("webhook_lead_unsubscribed.doc.json"))
    args = ["--config", config(tmp_path), "webhook-event", "--vendor", "smartlead", "--secret-env", "SL_SECRET", "--payload", body, "--headers", headers, "--no-highlevel"]
    assert main(args) == 1 and '401 {"error": "stale"}' in capsys.readouterr().out  # no --at: it is checked against now
    monkeypatch.setenv("SL_SECRET", "whsec_" + "b3RoZXItc2VjcmV0LW90aGVyLXNlY3JldC1vdGhlciE=")
    assert main(args + ["--at", str(NOW)]) == 1 and '"signature"' in capsys.readouterr().out
    assert not (tmp_path / "sup.txt").exists() or (tmp_path / "sup.txt").read_text(encoding="utf-8") == ""
    monkeypatch.delenv("SL_SECRET")
    assert main(args) == 2 and "SL_SECRET" in capsys.readouterr().err


def test_webhook_event_answers_an_acquisity_verification_with_the_code(tmp_path, capsys, cfg_env):
    payload = json.loads((OUTBOUND / "contracts" / "acquisity" / "webhook_verification.doc.json").read_text(encoding="utf-8"))
    body, headers = delivery_files(tmp_path, "acquisity", payload)
    assert main(["--config", config(tmp_path), "webhook-event", "--vendor", "acquisity", "--secret-env", "AQ_SECRET", "--payload", body, "--headers", headers, "--at", str(NOW), "--no-highlevel"]) == 0
    assert '200 {"challenge": "one-time-code-123"}' in capsys.readouterr().out


def test_webhook_serve_listens_verifies_a_real_post_and_stops(tmp_path, cfg_env):
    env = {**os.environ, "SL_SECRET": SL_SECRET, "PYTHONPATH": str(OUTBOUND), "PYTHONIOENCODING": "utf-8"}
    cfg = config(tmp_path)
    proc = subprocess.Popen(
        [sys.executable, "-m", "outbound", "--config", cfg, "webhook-serve", "--vendor", "smartlead", "--secret-env", "SL_SECRET", "--port", "0", "--no-highlevel"],
        cwd=OUTBOUND, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8",
    )
    try:
        line = proc.stdout.readline()
        assert "receiving smartlead events on http://127.0.0.1:" in line
        url = line.split("on ", 1)[1].split(" ", 1)[0]
        import time

        raw = json.dumps(load_sl("webhook_lead_unsubscribed.doc.json")).encode()
        req = urllib.request.Request(url, data=raw, method="POST", headers=wh.sign_smartlead(SL_SECRET, "m", int(time.time()), raw))
        with urllib.request.urlopen(req, timeout=10) as res:
            assert res.status == 200 and json.loads(res.read()) == {"ok": True, "suppressed": True}
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=10)
        proc.stdout.close()
        proc.stderr.close()
    assert (tmp_path / "sup.txt").read_text(encoding="utf-8").splitlines() == ["owner@example.com"]
