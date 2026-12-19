"""The Smartlead client against the stand-in written from the API pages: campaign, sequence, inboxes, leads in batches, stats, status, webhooks, and the refusals."""

from __future__ import annotations

import json
import random
from pathlib import Path

import pytest

from outbound import smartlead as sl
from outbound.http import VendorError
from outbound.sequence import Step, parse_steps
from outbound.smartlead import Smartlead, idem_key, parse_account, parse_stats, sequences_body, to_smartlead_lead, total_uploaded

from .fakes.smartlead import KEY

CONTRACTS = Path(__file__).resolve().parent.parent / "contracts" / "smartlead"
STEPS = [Step(0, "Quick question", "Hi {{first_name}}, one line."), Step(3, "Re: Quick question", "Following up.")]


def load(name):
    return json.loads((CONTRACTS / name).read_text(encoding="utf-8"))


def make(fake, clock, env=None, **kw):
    fake.clock = clock
    return Smartlead.from_env("SMARTLEAD_KEY", fake.base + "/api/v1", env=env or {"SMARTLEAD_KEY": KEY}, sleep=clock.sleep, **kw)


def rows(n, start=0):
    return [{"email": f"user{i}@acme.com", "first_name": f"U{i}", "Company Name": "Acme", "region": "EU"} for i in range(start, start + n)]


def account(i, **kw):
    return {**load("email_accounts.doc.json")[0], "id": i, "from_email": f"box{i}@sending.example", "username": f"box{i}@sending.example", **kw}


# ---- key, campaign, sequence ---------------------------------------------------------------------------------------------------------------
def test_the_key_check_answers_for_a_good_key_and_refuses_a_bad_one_without_printing_it(smartlead_fake, clock):
    assert make(smartlead_fake, clock).check_key()["email"] == "owner@example.com"
    bad = make(smartlead_fake, clock, env={"SMARTLEAD_KEY": "wrong-key-value"})
    with pytest.raises(VendorError) as exc:
        bad.check_key()
    assert exc.value.kind == "auth" and "wrong-key-value" not in str(exc.value) + repr(bad)
    assert smartlead_fake.calls("/api/v1/users/get-by-api-key")[-1]["headers"]["authorization"] == "Bearer wrong-key-value"


def test_a_campaign_is_created_as_a_draft_and_asking_twice_makes_one(smartlead_fake, clock):
    c = make(smartlead_fake, clock)
    first = c.create_campaign("Kitchen remodelers")
    second = c.create_campaign("Kitchen remodelers")
    assert first == second and first.name == "Kitchen remodelers"
    assert smartlead_fake.effects == 1 and len(smartlead_fake.campaigns) == 1
    assert smartlead_fake.campaigns[first.id]["status"] == "DRAFTED"
    sent = smartlead_fake.calls("/api/v1/campaigns/create")
    assert sent[0]["json"] == {"name": "Kitchen remodelers"} and sent[0]["headers"]["x-smartlead-idempotency-key"] == sent[1]["headers"]["x-smartlead-idempotency-key"]
    with pytest.raises(ValueError):
        c.create_campaign("   ")


def test_two_different_names_make_two_campaigns_because_the_key_follows_the_name(smartlead_fake, clock):
    c = make(smartlead_fake, clock)
    a, b = c.create_campaign("One"), c.create_campaign("Two")
    assert a.id != b.id and len(smartlead_fake.campaigns) == 2 and smartlead_fake.effects == 2


def test_a_sequence_goes_up_with_the_wait_in_days_and_comes_back_with_one_id_per_step(smartlead_fake, clock):
    c = make(smartlead_fake, clock)
    cid = c.create_campaign("Seq").id
    assert len(c.set_sequence(cid, STEPS)) == 2
    sent = smartlead_fake.calls(f"/api/v1/campaigns/{cid}/sequences")[0]["json"]["sequences"]
    assert [(s["seq_number"], s["seq_delay_details"], s["seq_type"]) for s in sent] == [(1, {"delay_in_days": 0}, "EMAIL"), (2, {"delay_in_days": 3}, "EMAIL")]
    with pytest.raises(ValueError):
        c.set_sequence(cid, [])
    assert len(smartlead_fake.calls(f"/api/v1/campaigns/{cid}/sequences")) == 1


def test_a_sequence_file_with_a_bad_step_is_refused_before_any_request():
    for bad in (
        {"steps": []}, {"steps": [{"delay_days": 2, "subject": "s", "body": "b"}]}, {"steps": [{"delay_days": 0, "subject": "", "body": "b"}]},
        {"steps": [{"delay_days": 0, "subject": "s", "body": " "}]}, {"steps": [{"delay_days": -1, "subject": "s", "body": "b"}]}, {"steps": ["x"]},
        {"steps": [{"delay_days": 0, "subject": "s", "body": "b"}] * 11},
    ):
        with pytest.raises(ValueError):
            parse_steps(bad)
    assert [s.delay_days for s in parse_steps({"steps": [{"delay_days": 0, "subject": "s", "body": "b"}, {"delay_days": 4, "subject": "s2", "body": "b2"}]})] == [0, 4]
    assert sequences_body(STEPS)["sequences"][1]["email_body"] == "Following up."


# ---- inboxes -------------------------------------------------------------------------------------------------------------------------------
def test_inboxes_are_listed_across_pages_and_never_carry_a_password_field(smartlead_fake, clock):
    smartlead_fake.accounts = [account(i) for i in range(1, 251)]
    got = make(smartlead_fake, clock).list_email_accounts(page_size=100)
    assert [a.id for a in got] == list(range(1, 251)) and len(smartlead_fake.calls("/api/v1/email-accounts")) == 3
    q = smartlead_fake.calls("/api/v1/email-accounts")[1]["query"]
    assert q["offset"] == ["100"] and q["limit"] == ["100"]
    assert not any("password" in f for f in sl.EmailAccount.__dataclass_fields__)
    with pytest.raises(ValueError):
        make(smartlead_fake, clock).list_email_accounts(page_size=501)


def test_the_documented_account_row_reads_into_a_typed_account_and_a_row_without_an_id_is_refused():
    a = parse_account(load("email_accounts.doc.json")[0])
    assert (a.id, a.from_email, a.daily_limit, a.sent_today, a.smtp_ok, a.imap_ok, a.kind, a.warmup_status, a.campaigns) == (123, "john@example.com", 50, 25, True, True, "GMAIL", "ACTIVE", 3)
    with pytest.raises(VendorError):
        parse_account({"from_email": "x@y.com"})


def test_inboxes_are_attached_once_and_an_unknown_one_is_refused(smartlead_fake, clock):
    smartlead_fake.accounts = [account(1), account(2)]
    c = make(smartlead_fake, clock)
    cid = c.create_campaign("Inboxes").id
    assert c.attach_email_accounts(cid, [2, 1, 2]) == 2
    assert smartlead_fake.campaigns[cid]["accounts"] == {1, 2}
    assert smartlead_fake.calls(f"/api/v1/campaigns/{cid}/email-accounts")[0]["json"] == {"email_account_ids": [1, 2]}
    with pytest.raises(VendorError) as exc:
        c.attach_email_accounts(cid, [99])
    assert exc.value.kind == "bad_request"
    with pytest.raises(ValueError):
        c.attach_email_accounts(cid, [])


# ---- leads ---------------------------------------------------------------------------------------------------------------------------------
def test_leads_go_up_in_batches_with_a_result_and_a_key_per_batch(smartlead_fake, clock):
    c = make(smartlead_fake, clock)
    cid = c.create_campaign("Leads").id
    results = c.add_leads(cid, rows(1250), batch_size=500)
    assert [(r.index, r.sent, r.uploaded) for r in results] == [(0, 500, 500), (1, 500, 500), (2, 250, 250)]
    assert total_uploaded(results) == 1250 == len(smartlead_fake.campaigns[cid]["leads"])
    assert len({r.idempotency_key for r in results}) == 3 and all(r.error is None for r in results)
    assert all(len(call["json"]["lead_list"]) <= 500 for call in smartlead_fake.calls(f"/api/v1/campaigns/{cid}/leads"))


def test_the_block_and_unsubscribe_lists_are_never_switched_off_by_this_client(smartlead_fake, clock):
    c = make(smartlead_fake, clock)
    cid = c.create_campaign("Safe").id
    c.add_leads(cid, rows(2))
    settings = smartlead_fake.calls(f"/api/v1/campaigns/{cid}/leads")[0]["json"]["settings"]
    assert settings == {"ignore_global_block_list": False, "ignore_unsubscribe_list": False, "ignore_duplicate_leads_in_other_campaign": False}


def test_a_lead_that_is_already_in_the_campaign_is_counted_as_a_duplicate_and_stored_once(smartlead_fake, clock):
    c = make(smartlead_fake, clock)
    cid = c.create_campaign("Dupes").id
    c.add_leads(cid, [{"email": "a@x.com"}, {"email": "b@x.com"}])
    r = c.add_leads(cid, [{"email": "A@x.com"}, {"email": "c@x.com"}, {"email": "c@x.com"}])[0]
    assert (r.sent, r.uploaded, r.duplicates) == (3, 1, 2)
    assert smartlead_fake.campaigns[cid]["leads"] == ["a@x.com", "b@x.com", "c@x.com"]


def test_the_vendors_own_counts_for_bad_blocked_and_unsubscribed_addresses_are_carried_into_the_result(smartlead_fake, clock):
    smartlead_fake.blocklist.add("blocked@x.com")
    smartlead_fake.unsubscribed.add("gone@x.com")
    c = make(smartlead_fake, clock)
    cid = c.create_campaign("Counts").id
    r = c.add_leads(cid, [{"email": "ok@x.com"}, {"email": "bad"}, {"email": "blocked@x.com"}, {"email": "gone@x.com"}])[0]
    assert (r.uploaded, r.invalid, r.blocked, r.unsubscribed) == (1, 1, 1, 1)


def test_resending_the_same_file_resends_the_same_keys_and_the_vendor_stores_nothing_twice(smartlead_fake, clock):
    c = make(smartlead_fake, clock)
    cid = c.create_campaign("Again").id
    first = c.add_leads(cid, rows(30), batch_size=10)
    again = c.add_leads(cid, rows(30), batch_size=10)
    assert [r.idempotency_key for r in first] == [r.idempotency_key for r in again]
    assert smartlead_fake.effects == 31 and len(smartlead_fake.campaigns[cid]["leads"]) == 30  # 30 leads and the one campaign


def test_a_different_batch_never_shares_a_key_with_another(smartlead_fake):
    a, b = ["a@x.com"], ["b@x.com"]
    assert idem_key("p", a) != idem_key("p", b) and idem_key("p", a) == idem_key("p", a) and idem_key("p-1", a) != idem_key("p-2", a)


def test_a_column_the_api_does_not_know_becomes_a_custom_field_so_the_strict_schema_accepts_the_lead(smartlead_fake, clock):
    lead = to_smartlead_lead({"Email": "a@x.com", "First Name": "A", "Company": "Acme", "Phone": "+1555", "Region": "EU", "empty": "", "nested": {"x": 1}})
    assert lead == {"email": "a@x.com", "first_name": "A", "company_name": "Acme", "phone_number": "+1555", "custom_fields": {"region": "EU"}}
    c = make(smartlead_fake, clock)
    cid = c.create_campaign("Custom").id
    assert c.add_leads(cid, rows(1))[0].uploaded == 1
    sent = smartlead_fake.calls(f"/api/v1/campaigns/{cid}/leads")[-1]["json"]["lead_list"][0]
    assert sent["custom_fields"] == {"region": "EU"} and set(sent) <= set(sl.LEAD_FIELDS) | {"phone_number", "custom_fields"}


def test_a_row_with_no_email_is_refused_before_anything_is_sent_and_the_batch_size_is_bounded(smartlead_fake, clock):
    c = make(smartlead_fake, clock)
    cid = c.create_campaign("Bounds").id
    with pytest.raises(ValueError, match="no email"):
        c.add_leads(cid, [{"email": "a@x.com"}, {"first_name": "B"}])
    for bad in (0, 1001):
        with pytest.raises(ValueError, match="between 1 and 1000"):
            c.add_leads(cid, rows(1), batch_size=bad)
    assert smartlead_fake.calls(f"/api/v1/campaigns/{cid}/leads") == []
    assert c.add_leads(cid, rows(1000), batch_size=1000)[0].uploaded == 1000


def test_a_rejected_batch_is_recorded_and_the_next_batch_still_runs(smartlead_fake, clock):
    c = make(smartlead_fake, clock)
    cid = c.create_campaign("Reject").id
    smartlead_fake.queue("ok", "400", "ok")
    results = c.add_leads(cid, rows(30), batch_size=10)
    assert [r.error for r in results] == [None, "bad_request", None] and [r.uploaded for r in results] == [10, 0, 10]


def test_a_rejected_key_stops_the_run_at_the_first_batch(smartlead_fake, clock):
    cid = make(smartlead_fake, clock).create_campaign("Auth").id
    bad = make(smartlead_fake, clock, env={"SMARTLEAD_KEY": "wrong-key-value"})
    with pytest.raises(VendorError) as exc:
        bad.add_leads(cid, rows(30), batch_size=10)
    assert exc.value.kind == "auth" and len(smartlead_fake.calls(f"/api/v1/campaigns/{cid}/leads")) == 1


def test_an_exhausted_lead_allowance_is_reported_and_the_run_stops_instead_of_sending_every_batch(smartlead_fake, clock):
    c = make(smartlead_fake, clock)
    cid = c.create_campaign("Allowance").id
    smartlead_fake.lead_allowance = 5
    results = c.add_leads(cid, rows(30), batch_size=10)
    assert len(results) == 1 and results[0].lead_limit_exhausted and results[0].error == "lead_limit_exhausted" and results[0].uploaded == 5


@pytest.mark.parametrize("seed", range(40))
def test_property_every_row_is_sent_once_in_a_bounded_batch_and_a_rerun_stores_nothing_new(smartlead_fake, clock, seed):
    rng = random.Random(seed)
    pool = [f"p{rng.randint(0, 40)}@{rng.choice(['a.com', 'b.io', 'A.com'])}" for _ in range(rng.randint(1, 100))]
    data = [{"email": e, "first_name": "x"} for e in pool]
    size = rng.randint(1, 50)
    c = make(smartlead_fake, clock)
    cid = c.create_campaign(f"Prop {seed}").id
    first = c.add_leads(cid, data, batch_size=size)
    sent = [call["json"]["lead_list"] for call in smartlead_fake.calls(f"/api/v1/campaigns/{cid}/leads")]
    assert sum(len(b) for b in sent) == len(data) == sum(r.sent for r in first)
    assert all(1 <= len(b) <= size for b in sent)
    assert [lead["email"] for b in sent for lead in b] == pool, "rows were reordered or lost between batches"
    stored = sorted(smartlead_fake.campaigns[cid]["leads"])
    assert stored == sorted({e.lower() for e in pool}) and sum(r.uploaded for r in first) == len(stored)
    effects = smartlead_fake.effects
    c.add_leads(cid, data, batch_size=size)
    assert sorted(smartlead_fake.campaigns[cid]["leads"]) == stored and smartlead_fake.effects == effects


# ---- rate limits, conflicts, server errors ---------------------------------------------------------------------------------------------------
def test_a_429_with_retry_after_is_waited_and_the_same_batch_is_resent_with_the_same_key(smartlead_fake, clock):
    c = make(smartlead_fake, clock)
    cid = c.create_campaign("Limit").id
    smartlead_fake.queue("429_retry_after", "ok")
    r = c.add_leads(cid, rows(3))[0]
    assert r.uploaded == 3 and clock.sleeps == [7.0]
    sent = smartlead_fake.calls(f"/api/v1/campaigns/{cid}/leads")
    assert sent[0]["headers"]["x-smartlead-idempotency-key"] == sent[1]["headers"]["x-smartlead-idempotency-key"] and smartlead_fake.effects == 4


def test_a_429_with_no_header_waits_a_capped_doubling_backoff_and_gives_up_after_the_last_try(smartlead_fake, clock):
    c = make(smartlead_fake, clock)
    smartlead_fake.queue("429", "429", "429", "429")
    with pytest.raises(VendorError) as exc:
        c.check_key()
    assert exc.value.kind == "rate_limited" and clock.sleeps == [1.0, 2.0, 4.0] and len(smartlead_fake.calls("/api/v1/users/get-by-api-key")) == 4


def test_a_wait_longer_than_the_cap_ends_the_call_instead_of_sleeping_for_minutes(smartlead_fake, clock):
    c = make(smartlead_fake, clock, max_wait_s=5.0)
    smartlead_fake.queue("429_retry_after")
    with pytest.raises(VendorError) as exc:
        c.check_key()
    assert exc.value.kind == "rate_limited" and clock.sleeps == []


def test_a_409_means_the_first_call_is_still_running_so_the_client_waits_and_resends_the_same_key(smartlead_fake, clock):
    c = make(smartlead_fake, clock)
    smartlead_fake.queue("409_running", "ok")
    campaign = c.create_campaign("Running")
    assert campaign.name == "Running" and clock.sleeps == [2.0] and smartlead_fake.effects == 1
    sent = smartlead_fake.calls("/api/v1/campaigns/create")
    assert sent[0]["headers"]["x-smartlead-idempotency-key"] == sent[1]["headers"]["x-smartlead-idempotency-key"]
    smartlead_fake.queue("409_running", "409_running", "409_running")
    with pytest.raises(VendorError, match="still running"):
        c.create_campaign("Another")


def test_a_server_error_is_retried_and_then_reported(smartlead_fake, clock):
    c = make(smartlead_fake, clock)
    smartlead_fake.queue("500", "ok")
    assert c.check_key()["id"] == 1 and clock.sleeps == [1.0]
    smartlead_fake.queue("500", "500", "500", "500")
    with pytest.raises(VendorError) as exc:
        c.check_key()
    assert exc.value.kind == "server"


# ---- stats, status, webhooks ---------------------------------------------------------------------------------------------------------------
def test_the_documented_analytics_answer_reads_into_numbers_even_though_the_counts_are_strings():
    s = parse_stats(load("campaign_analytics.doc.json"))
    assert (s.campaign_id, s.status, s.leads, s.sent, s.opened, s.replied, s.bounced, s.unsubscribed, s.interested) == (123, "ACTIVE", 500, 1200, 540, 48, 12, 4, 12)
    with pytest.raises(VendorError):
        parse_stats({"name": "no id"})


def test_stats_are_read_for_a_campaign_and_an_unknown_id_is_a_refusal_not_a_zero(smartlead_fake, clock):
    c = make(smartlead_fake, clock)
    cid = c.create_campaign("Stats").id
    c.add_leads(cid, rows(4))
    smartlead_fake.analytics[cid] = {**load("campaign_analytics.doc.json"), "id": cid}
    assert c.campaign_stats(cid).sent == 1200
    with pytest.raises(VendorError, match="empty answer"):
        c.campaign_stats(424242)


def test_a_campaign_starts_only_with_a_sequence_and_the_status_word_is_checked_locally(smartlead_fake, clock):
    c = make(smartlead_fake, clock)
    cid = c.create_campaign("Start").id
    with pytest.raises(ValueError):
        c.set_status(cid, "ACTIVE")
    with pytest.raises(VendorError):
        c.set_status(cid, "START")
    assert smartlead_fake.campaigns[cid]["status"] == "DRAFTED"
    c.set_sequence(cid, STEPS)
    c.set_status(cid, "START")
    assert smartlead_fake.campaigns[cid]["status"] == "START"


def test_a_webhook_is_created_for_the_documented_events_and_a_bad_event_or_a_plain_http_url_is_refused_locally(smartlead_fake, clock):
    c = make(smartlead_fake, clock)
    cid = c.create_campaign("Hooks").id
    hook = c.create_webhook(cid, "replies", "https://hooks.example.com/smartlead")
    assert hook >= 500 and smartlead_fake.webhooks[0]["event_types"] == ["EMAIL_REPLY", "LEAD_UNSUBSCRIBED"]
    for bad_events in (("EMAIL_REPLIED",), ()):
        with pytest.raises(ValueError):
            c.create_webhook(cid, "x", "https://hooks.example.com/x", bad_events)
    with pytest.raises(ValueError, match="https"):
        c.create_webhook(cid, "x", "http://hooks.example.com/x")
    assert len(smartlead_fake.webhooks) == 1


def test_the_key_is_in_no_error_text_and_a_stand_in_url_left_in_a_config_cannot_reach_a_live_host(smartlead_fake, clock):
    bad = make(smartlead_fake, clock, env={"SMARTLEAD_KEY": "wrong-key-value"})
    with pytest.raises(VendorError) as exc:
        bad.create_campaign("x")
    assert "wrong-key-value" not in str(exc.value) + repr(bad)
    with pytest.raises(Exception, match="OUTBOUND_LIVE"):
        Smartlead("k" * 10, "https://server.smartlead.ai/api/v1")
