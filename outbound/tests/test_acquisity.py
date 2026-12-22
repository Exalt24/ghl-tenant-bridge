"""The Acquisity client against the stand-in written from the API pages: operations that finish later, draft campaign, sequence, leads, readiness, numbers, webhook endpoint, refusals."""

from __future__ import annotations

import json
import random
from pathlib import Path

import pytest

from outbound import acquisity as aq
from outbound import redact
from outbound.acquisity import Acquisity, idem_key, parse_metrics, parse_operation, sequence_body, to_acquisity_lead
from outbound.http import VendorError
from outbound.sequence import MAX_DELAY_DAYS, Step, parse_steps

from .fakes.acquisity import KEY, WS

CONTRACTS = Path(__file__).resolve().parent.parent / "contracts" / "acquisity"
STEPS = [Step(0, "Quick question", "Hi {{firstName}}, one line."), Step(3, "Re: Quick question", "Following up.")]


def load(name):
    return json.loads((CONTRACTS / name).read_text(encoding="utf-8"))


def make(fake, clock, env=None, **kw):
    fake.clock = clock
    env = env or {"ACQUISITY_KEY": KEY, "ACQUISITY_WORKSPACE": WS}
    return Acquisity.from_env("ACQUISITY_KEY", "ACQUISITY_WORKSPACE", fake.base + "/v1", env=env, sleep=clock.sleep, clock=clock.monotonic, **kw)


def rows(n, start=0):
    return [{"email": f"user{i}@acme.com", "first_name": f"U{i}", "Company": "Acme", "region": "EU"} for i in range(start, start + n)]


# ---- key and workspace ---------------------------------------------------------------------------------------------------------------------
def test_me_names_the_workspace_and_a_bad_key_or_workspace_is_refused_without_printing_the_key(acquisity_fake, clock):
    assert make(acquisity_fake, clock).me()["workspace"]["id"] == WS
    bad = make(acquisity_fake, clock, env={"ACQUISITY_KEY": "wrong-key-value", "ACQUISITY_WORKSPACE": WS})
    with pytest.raises(VendorError) as exc:
        bad.me()
    assert exc.value.kind == "auth" and "wrong-key-value" not in str(exc.value) + repr(bad)
    other = make(acquisity_fake, clock, env={"ACQUISITY_KEY": KEY, "ACQUISITY_WORKSPACE": "ws-9999"})
    with pytest.raises(VendorError) as exc2:
        other.create_campaign("x")
    assert exc2.value.kind == "auth" and "403" in str(exc2.value)
    with pytest.raises(ValueError):
        Acquisity(KEY, "a/b", acquisity_fake.base + "/v1")


# ---- operations ----------------------------------------------------------------------------------------------------------------------------
def test_a_draft_campaign_is_made_by_polling_its_operation_with_a_doubling_wait(acquisity_fake, clock):
    c = make(acquisity_fake, clock)
    cid = c.create_campaign("Kitchen remodelers")
    assert acquisity_fake.campaigns[cid]["status"] == "draft" and clock.sleeps == [1.0, 2.0, 4.0]
    first = acquisity_fake.calls(f"/v1/workspaces/{WS}/campaigns")[0]
    assert first["json"] == {"name": "Kitchen remodelers"} and first["headers"]["idempotency-key"] and first["headers"]["authorization"] == f"Bearer {KEY}"
    assert [r["path"] for r in acquisity_fake.requests if r["path"].startswith("/v1/operations/")] and all(r["method"] == "GET" for r in acquisity_fake.requests if r["path"].startswith("/v1/operations/"))


def test_asking_for_the_same_campaign_twice_makes_one_because_the_key_is_the_name(acquisity_fake, clock):
    c = make(acquisity_fake, clock)
    assert c.create_campaign("Same") == c.create_campaign("Same")
    assert acquisity_fake.effects == 1 and len(acquisity_fake.campaigns) == 1
    with pytest.raises(ValueError):
        c.create_campaign(" ")


def test_two_different_names_make_two_campaigns_because_the_key_follows_the_name(acquisity_fake, clock):
    c = make(acquisity_fake, clock)
    assert c.create_campaign("One") != c.create_campaign("Two") and len(acquisity_fake.campaigns) == 2 and acquisity_fake.effects == 2


def test_a_workspace_with_no_sending_set_up_gets_a_refusal_that_names_the_code_and_creates_nothing(acquisity_fake, clock):
    acquisity_fake.sending_ready = False
    with pytest.raises(VendorError) as exc:
        make(acquisity_fake, clock).create_campaign("Nope")
    assert exc.value.kind == "bad_request" and "failed_precondition" in str(exc.value) and acquisity_fake.campaigns == {}


def test_an_operation_that_never_ends_is_given_up_after_the_poll_cap(acquisity_fake, clock):
    acquisity_fake.polls_needed = 100
    with pytest.raises(VendorError) as exc:
        make(acquisity_fake, clock, max_polls=3).create_campaign("Slow")
    assert exc.value.kind == "server" and len(clock.sleeps) == 3 and len([r for r in acquisity_fake.requests if r["path"].startswith("/v1/operations/")]) == 3


def test_the_wait_between_polls_is_capped_at_thirty_seconds(acquisity_fake, clock):
    acquisity_fake.polls_needed = 9
    make(acquisity_fake, clock, max_polls=12).create_campaign("Cap")
    assert clock.sleeps == [1.0, 2.0, 4.0, 8.0, 16.0, 30.0, 30.0, 30.0, 30.0, 30.0]


def test_a_location_that_names_another_operation_is_refused_and_no_foreign_host_is_ever_called(acquisity_fake, clock):
    c = make(acquisity_fake, clock)
    with pytest.raises(VendorError) as exc:
        c._operation({"location": "https://evil.example/v1/operations/other"}, {"id": "mine", "status": "queued"})
    assert exc.value.kind == "bad_response" and acquisity_fake.requests == []


def test_the_operation_envelope_is_read_and_a_body_without_an_id_is_refused():
    ok = parse_operation(load("operation_succeeded.assumed.json"))
    assert (ok.status, ok.result["id"], ok.error_code) == ("succeeded", "c0ffee00-1111-4222-8333-444455556666", None)
    bad = parse_operation(load("operation_failed.assumed.json"))
    assert (bad.status, bad.error_code) == ("failed", "failed_precondition")
    assert parse_operation(load("operation_queued.doc.json")).status == "queued"
    with pytest.raises(VendorError):
        parse_operation({"status": "queued"})


# ---- sequence and leads --------------------------------------------------------------------------------------------------------------------
def test_a_sequence_goes_up_as_steps_with_the_wait_in_days_and_a_variant_of_subject_and_body(acquisity_fake, clock):
    c = make(acquisity_fake, clock)
    cid = c.create_campaign("Seq")
    c.set_sequence(cid, STEPS)
    sent = acquisity_fake.calls(f"/v1/workspaces/{WS}/campaigns/{cid}/sequence")[0]["json"]
    assert sent == {"steps": [{"delayInDays": 0, "variants": [{"subject": "Quick question", "body": "Hi {{firstName}}, one line."}]}, {"delayInDays": 3, "variants": [{"subject": "Re: Quick question", "body": "Following up."}]}]}
    assert len(acquisity_fake.campaigns[cid]["sequence"]) == 2 and "niche" not in sent
    with pytest.raises(ValueError):
        c.set_sequence(cid, [])
    assert sequence_body(STEPS)["steps"][1]["delayInDays"] == 3


def test_leads_go_up_in_batches_each_with_an_idempotency_key_and_a_result(acquisity_fake, clock):
    c = make(acquisity_fake, clock)
    cid = c.create_campaign("Leads")
    results = c.add_leads(cid, rows(1250), batch_size=500)
    assert [(r.index, r.sent, r.status, r.dispatch_status, r.error) for r in results] == [(0, 500, "succeeded", "dispatched", None), (1, 500, "succeeded", "dispatched", None), (2, 250, "succeeded", "dispatched", None)]
    assert len(acquisity_fake.campaigns[cid]["leads"]) == 1250 and len({r.idempotency_key for r in results}) == 3
    calls = acquisity_fake.calls(f"/v1/workspaces/{WS}/campaigns/{cid}/leads")
    assert all(call["headers"]["idempotency-key"] and len(call["json"]["leads"]) <= 500 for call in calls)
    assert calls[0]["json"]["skipExistingInOtherCampaigns"] is True and calls[0]["json"]["includePreviouslyContacted"] is False


def test_a_column_the_api_does_not_know_becomes_a_custom_variable_and_a_known_one_is_renamed(acquisity_fake, clock):
    lead = to_acquisity_lead({"Email": "a@x.com", "first_name": "A", "Company Name": "Acme", "job_title": "Owner", "Region": "EU", "empty": "", "nested": {"x": 1}})
    assert lead == {"email": "a@x.com", "firstName": "A", "company": "Acme", "title": "Owner", "customVariables": {"region": "EU"}}
    c = make(acquisity_fake, clock)
    cid = c.create_campaign("Cols")
    assert c.add_leads(cid, rows(1))[0].error is None
    sent = acquisity_fake.calls(f"/v1/workspaces/{WS}/campaigns/{cid}/leads")[-1]["json"]["leads"][0]
    assert sent["customVariables"] == {"region": "EU"} and set(sent) <= aq.LEAD_FIELDS | {"customVariables"}


def test_a_row_with_no_email_is_refused_before_anything_is_sent_and_the_batch_size_is_bounded(acquisity_fake, clock):
    c = make(acquisity_fake, clock)
    cid = c.create_campaign("Bounds")
    sent_before = len(acquisity_fake.requests)
    with pytest.raises(ValueError, match="no email"):
        c.add_leads(cid, [{"email": "a@x.com"}, {"first_name": "B"}])
    for bad in (0, 1001):
        with pytest.raises(ValueError, match="between 1 and 1000"):
            c.add_leads(cid, rows(1), batch_size=bad)
    assert len(acquisity_fake.requests) == sent_before
    assert c.add_leads(cid, rows(1000), batch_size=1000)[0].error is None


def test_a_bad_address_makes_that_batch_a_recorded_refusal_and_the_next_batch_still_runs(acquisity_fake, clock):
    c = make(acquisity_fake, clock)
    cid = c.create_campaign("Bad")
    data = rows(20)
    data[12]["email"] = "not-an-address"
    results = c.add_leads(cid, data, batch_size=10)
    assert [r.error for r in results] == [None, "bad_request"] and len(acquisity_fake.campaigns[cid]["leads"]) == 10


def test_a_batch_whose_dispatch_timed_out_is_recorded_and_never_resent(acquisity_fake, clock):
    c = make(acquisity_fake, clock)
    cid = c.create_campaign("Timeout")
    acquisity_fake.queue("timed_out")
    results = c.add_leads(cid, rows(5))
    assert results[0].status == "needs_attention" and results[0].dispatch_status == "timed_out" and results[0].error == "timed_out"
    assert len(acquisity_fake.calls(f"/v1/workspaces/{WS}/campaigns/{cid}/leads")) == 1


def test_resending_the_same_file_resends_the_same_keys_and_the_vendor_stores_nothing_twice(acquisity_fake, clock):
    c = make(acquisity_fake, clock)
    cid = c.create_campaign("Again")
    first = c.add_leads(cid, rows(30), batch_size=10)
    again = c.add_leads(cid, rows(30), batch_size=10)
    assert [r.idempotency_key for r in first] == [r.idempotency_key for r in again] and all(r.error is None for r in again)
    assert acquisity_fake.effects == 31 and len(acquisity_fake.campaigns[cid]["leads"]) == 30


def test_a_lead_already_in_the_campaign_is_stored_once(acquisity_fake, clock):
    c = make(acquisity_fake, clock)
    cid = c.create_campaign("Dupes")
    c.add_leads(cid, [{"email": "a@x.com"}, {"email": "b@x.com"}])
    c.add_leads(cid, [{"email": "A@x.com"}, {"email": "c@x.com"}])
    assert acquisity_fake.campaigns[cid]["leads"] == ["a@x.com", "b@x.com", "c@x.com"]


def test_a_different_batch_never_shares_a_key_with_another():
    assert idem_key("p", "c", ["a@x.com"]) != idem_key("p", "c", ["b@x.com"]) and idem_key("p-1", "c", ["a@x.com"]) != idem_key("p-2", "c", ["a@x.com"])
    assert idem_key("p", "c", ["a@x.com"]) == idem_key("p", "c", ["a@x.com"]) and idem_key("p", "c1", ["a@x.com"]) != idem_key("p", "c2", ["a@x.com"])


@pytest.mark.parametrize("seed", range(40))
def test_property_every_row_is_sent_once_in_a_bounded_batch_and_a_rerun_stores_nothing_new(acquisity_fake, clock, seed):
    rng = random.Random(seed)
    pool = [f"p{rng.randint(0, 40)}@{rng.choice(['a.com', 'b.io', 'A.com'])}" for _ in range(rng.randint(1, 100))]
    data = [{"email": e, "first_name": "x"} for e in pool]
    size = rng.randint(1, 50)
    c = make(acquisity_fake, clock)
    cid = c.create_campaign(f"Prop {seed}")
    first = c.add_leads(cid, data, batch_size=size)
    sent = [call["json"]["leads"] for call in acquisity_fake.calls(f"/v1/workspaces/{WS}/campaigns/{cid}/leads")]
    assert sum(len(b) for b in sent) == len(data) == sum(r.sent for r in first) and all(1 <= len(b) <= size for b in sent)
    assert [lead["email"] for b in sent for lead in b] == pool, "rows were reordered or lost between batches"
    stored = sorted(acquisity_fake.campaigns[cid]["leads"])
    assert stored == sorted({e.lower() for e in pool})
    effects = acquisity_fake.effects
    again = c.add_leads(cid, data, batch_size=size)
    assert sorted(acquisity_fake.campaigns[cid]["leads"]) == stored and acquisity_fake.effects == effects and all(r.error is None for r in again)


# ---- readiness, numbers, inboxes, pause ------------------------------------------------------------------------------------------------------
def test_readiness_lists_what_is_missing_and_is_true_once_it_is_all_there(acquisity_fake, clock):
    c = make(acquisity_fake, clock)
    cid = c.create_campaign("Ready")
    r = c.validate(cid)
    assert not r.ready and r.missing == ("leads_missing", "sequence_missing")
    c.set_sequence(cid, STEPS)
    c.add_leads(cid, rows(2))
    assert c.validate(cid).ready and c.validate(cid).missing == ()
    with pytest.raises(VendorError, match="not found"):
        c.validate("no-such-campaign")


def test_the_documented_metrics_answer_reads_into_numbers_and_one_without_metrics_is_refused(acquisity_fake, clock):
    m = parse_metrics(load("campaign_metrics.doc.json"))
    assert (m.sent, m.replies, m.unique_replies, m.bounced, m.open_rate, m.reply_rate, m.bounce_rate, m.meetings) == (1200, 48, 40, 12, 0.45, 0.033, 0.01, 4)
    with pytest.raises(VendorError):
        parse_metrics({"data": {}})
    c = make(acquisity_fake, clock)
    cid = c.create_campaign("Metrics")
    acquisity_fake.metrics[cid] = load("campaign_metrics.doc.json")
    assert c.metrics(cid).sent == 1200


def test_the_sending_accounts_come_from_their_operation(acquisity_fake, clock):
    got = make(acquisity_fake, clock).sending_accounts()
    assert got["summary"]["active"] == 1 and got["accounts"][0]["email"] == "alex@sending-domain.com"


def test_a_campaign_can_be_paused_and_there_is_no_launch_call_in_the_client(acquisity_fake, clock):
    c = make(acquisity_fake, clock)
    cid = c.create_campaign("Pause")
    c.pause(cid)
    assert acquisity_fake.campaigns[cid]["status"] == "paused"
    assert not hasattr(c, "launch") and not any(r["path"].endswith("/launch") for r in acquisity_fake.requests)


# ---- webhook endpoint ----------------------------------------------------------------------------------------------------------------------
def test_a_webhook_endpoint_is_created_and_its_one_time_secret_is_masked_everywhere_after(acquisity_fake, clock):
    c = make(acquisity_fake, clock)
    hook = c.create_webhook("https://hooks.example.com/acq")
    assert hook.verification_status == "pending" and hook.secret == "whsec-test-secret-value"
    assert hook.secret not in repr(hook) and hook.secret not in redact.mask(f"error: {hook.secret}")
    assert acquisity_fake.webhooks[0]["events"] == ["inbox.reply.received"]
    for bad in ("http://hooks.example.com/x", "ftp://x"):
        with pytest.raises(ValueError, match="https"):
            c.create_webhook(bad)
    with pytest.raises(ValueError):
        c.create_webhook("https://hooks.example.com/x", ())
    assert len(acquisity_fake.webhooks) == 1


# ---- limits and refusals -------------------------------------------------------------------------------------------------------------------
def test_a_429_with_retry_after_is_waited_and_the_call_repeated(acquisity_fake, clock):
    acquisity_fake.queue("429_retry_after", "ok")
    assert make(acquisity_fake, clock).me()["workspace"]["id"] == WS and clock.sleeps == [9.0]


def test_a_429_with_no_header_backs_off_and_gives_up(acquisity_fake, clock):
    acquisity_fake.queue("429", "429", "429", "429")
    with pytest.raises(VendorError) as exc:
        make(acquisity_fake, clock).me()
    assert exc.value.kind == "rate_limited" and clock.sleeps == [1.0, 2.0, 4.0]


def test_the_client_keeps_under_the_documented_calls_per_window_by_waiting_so_the_vendor_never_answers_429(acquisity_fake, clock):
    c = make(acquisity_fake, clock, calls_per_window=5)
    for _ in range(12):
        c.me()
    assert [r["status"] for r in acquisity_fake.calls("/v1/me")] == [200] * 12 and sum(clock.sleeps) >= 1200


def test_a_server_error_is_retried_and_then_reported(acquisity_fake, clock):
    acquisity_fake.queue("500", "ok")
    assert make(acquisity_fake, clock).me() and clock.sleeps == [1.0]
    acquisity_fake.queue("500", "500", "500", "500")
    with pytest.raises(VendorError) as exc:
        make(acquisity_fake, clock).me()
    assert exc.value.kind == "server"


def test_the_error_code_is_in_the_message_and_the_body_text_never_is(acquisity_fake, clock):
    c = make(acquisity_fake, clock)
    cid = c.create_campaign("Codes")
    with pytest.raises(VendorError) as exc:
        c._send("POST", f"/workspaces/{WS}/campaigns/{cid}/leads", json_body={"leads": [{"email": "a@x.com"}]})
    assert "428" in str(exc.value) and "idempotency_key_required" in str(exc.value) and "Idempotency-Key header" not in str(exc.value)


def test_a_stand_in_url_left_in_a_config_cannot_reach_a_live_host():
    with pytest.raises(Exception, match="OUTBOUND_LIVE"):
        Acquisity("k" * 10, WS, "https://api.acquisity.ai/v1")


def test_a_wait_that_is_negative_too_long_or_not_a_whole_number_is_refused():
    for bad in (-1, MAX_DELAY_DAYS + 1, 1.5, "2", True):
        with pytest.raises(ValueError, match="delay_days"):
            parse_steps([{"delay_days": 0, "subject": "s", "body": "b"}, {"delay_days": bad, "subject": "s", "body": "b"}])


def test_a_key_rejected_during_a_lead_upload_stops_at_that_batch(acquisity_fake, clock):
    c = make(acquisity_fake, clock)
    cid = c.create_campaign("Rejected")
    acquisity_fake.queue("401")
    with pytest.raises(VendorError) as exc:
        c.add_leads(cid, rows(20), batch_size=10)
    assert exc.value.kind == "auth" and len(acquisity_fake.calls(f"/v1/workspaces/{WS}/campaigns/{cid}/leads")) == 1
