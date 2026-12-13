"""The Instantly client against the stand-in written from the API v2 pages: batches, idempotency, analytics, the Unibox and its rate limit."""

from __future__ import annotations

import json
import random
from pathlib import Path

import pytest

from outbound import instantly as ins
from outbound.http import VendorError
from outbound.instantly import Instantly, batch_key, parse_campaign_stats, parse_reply, to_instantly_lead, total_uploaded

from .fakes.instantly import KEY

CONTRACTS = Path(__file__).resolve().parent.parent / "contracts" / "instantly"


def load(name):
    return json.loads((CONTRACTS / name).read_text(encoding="utf-8"))


def make(fake, clock, env=None, **kw):
    fake.clock = clock
    return Instantly.from_env("INSTANTLY_KEY", fake.base + "/api/v2", env=env or {"INSTANTLY_KEY": KEY}, sleep=clock.sleep, clock=clock.monotonic, **kw)


def rows(n, start=0):
    return [{"email": f"user{i}@acme.com", "first_name": f"U{i}", "Company Name": "Acme", "region": "EU"} for i in range(start, start + n)]


# ---- lists and leads ---------------------------------------------------------------------------------------------------------------------------
def test_a_lead_list_is_created_with_its_name(instantly_fake, clock):
    made = make(instantly_fake, clock).create_lead_list("Q1 outreach")
    assert made["name"] == "Q1 outreach" and made["id"] in instantly_fake.lists
    call = instantly_fake.calls("/api/v2/lead-lists")[0]
    assert call["json"] == {"name": "Q1 outreach"} and call["headers"]["authorization"] == f"Bearer {KEY}"


def test_leads_go_up_in_batches_with_a_result_per_batch(instantly_fake, clock):
    c = make(instantly_fake, clock)
    results = c.add_leads(rows(1250), list_id="L1", batch_size=500)
    assert [(r.index, r.sent, r.uploaded) for r in results] == [(0, 500, 500), (1, 500, 500), (2, 250, 250)]
    assert total_uploaded(results) == 1250 == len(instantly_fake.targets["L1"])
    assert len({r.idempotency_key for r in results}) == 3 and all(r.error is None for r in results)
    assert all(len(call["json"]["leads"]) <= 500 for call in instantly_fake.calls("/api/v2/leads/add"))


def test_a_campaign_target_sends_campaign_id_and_a_list_target_sends_list_id_never_both(instantly_fake, clock):
    c = make(instantly_fake, clock)
    c.add_leads(rows(2), campaign_id="C1")
    c.add_leads(rows(2, 10), list_id="L1")
    bodies = [call["json"] for call in instantly_fake.calls("/api/v2/leads/add")]
    assert "campaign_id" in bodies[0] and "list_id" not in bodies[0]
    assert "list_id" in bodies[1] and "campaign_id" not in bodies[1]
    for bad in (dict(), dict(campaign_id="C", list_id="L")):
        with pytest.raises(ValueError, match="exactly one"):
            c.add_leads(rows(1), **bad)


def test_batch_size_is_bounded_by_the_documented_thousand(instantly_fake, clock):
    c = make(instantly_fake, clock)
    for bad in (0, 1001):
        with pytest.raises(ValueError, match="between 1 and 1000"):
            c.add_leads(rows(1), list_id="L", batch_size=bad)
    assert c.add_leads(rows(1000), list_id="L", batch_size=1000)[0].uploaded == 1000
    assert len(instantly_fake.calls("/api/v2/leads/add")) == 1


def test_a_column_the_api_does_not_know_becomes_a_custom_variable_so_the_strict_schema_accepts_the_lead(instantly_fake, clock):
    lead = to_instantly_lead({"Email": "a@x.com", "First Name": "A", "Company Name": "Acme", "Region": "EU", "empty": "", "nested": {"x": 1}})
    assert lead == {"email": "a@x.com", "first_name": "A", "company_name": "Acme", "custom_variables": {"region": "EU"}}
    assert make(instantly_fake, clock).add_leads(rows(1), list_id="L")[0].uploaded == 1
    sent = instantly_fake.calls("/api/v2/leads/add")[-1]["json"]["leads"][0]
    assert sent["custom_variables"] == {"region": "EU"} and set(sent) <= {"email", "first_name", "company_name", "custom_variables"}


def test_a_campaign_upload_with_a_row_that_has_no_email_is_refused_before_anything_is_sent(instantly_fake, clock):
    with pytest.raises(ValueError, match="no email"):
        make(instantly_fake, clock).add_leads([{"email": "a@x.com"}, {"first_name": "B"}], campaign_id="C1")
    assert instantly_fake.calls("/api/v2/leads/add") == []


def test_resending_the_same_file_resends_the_same_keys_and_the_vendor_stores_nothing_twice(instantly_fake, clock):
    c = make(instantly_fake, clock)
    first = c.add_leads(rows(30), list_id="L1", batch_size=10)
    stored = list(instantly_fake.targets["L1"])
    again = c.add_leads(rows(30), list_id="L1", batch_size=10)
    assert [r.idempotency_key for r in first] == [r.idempotency_key for r in again]
    assert instantly_fake.targets["L1"] == stored and instantly_fake.effects == 30


def test_a_different_batch_never_shares_a_key_with_another_because_a_key_is_permanent(instantly_fake, clock):
    a, b = [{"email": "a@x.com"}], [{"email": "b@x.com"}]
    assert batch_key("p", 0, a) != batch_key("p", 0, b) != batch_key("p", 1, b)
    assert batch_key("p", 0, a) == batch_key("p", 0, a)
    assert len(batch_key("x" * 300, 0, a)) == 128
    c = make(instantly_fake, clock)
    c.add_leads(a, list_id="L1")
    assert c.add_leads(b, list_id="L1")[0].uploaded == 1  # same position, other addresses: a fresh key, so it is stored


def test_the_vendors_own_counts_are_carried_into_the_batch_result(instantly_fake, clock):
    instantly_fake.blocklist.add("blocked@x.com")
    batch = [{"email": "ok@x.com"}, {"email": "bad"}, {"email": "blocked@x.com"}, {"email": "OK@x.com"}]
    r = make(instantly_fake, clock).add_leads(batch, list_id="L1")[0]
    assert (r.sent, r.uploaded, r.invalid_email, r.in_blocklist, r.duplicate_email) == (4, 1, 1, 1, 1)
    again = make(instantly_fake, clock).add_leads([{"email": "ok@x.com"}], list_id="L1")[0]
    assert again.duplicated == 1 and again.uploaded == 0


def test_a_rejected_batch_is_recorded_and_the_next_batch_still_runs(instantly_fake, clock):
    instantly_fake.queue("ok", "400", "ok")
    results = make(instantly_fake, clock).add_leads(rows(30), list_id="L1", batch_size=10)
    assert [r.error for r in results] == [None, "bad_request", None] and [r.uploaded for r in results] == [10, 0, 10]


def test_a_rejected_key_stops_the_run_at_the_first_batch(instantly_fake, clock):
    bad = make(instantly_fake, clock, env={"INSTANTLY_KEY": "wrong-key-value"})
    with pytest.raises(VendorError) as exc:
        bad.add_leads(rows(30), list_id="L1", batch_size=10)
    assert exc.value.kind == "auth" and len(instantly_fake.calls("/api/v2/leads/add")) == 1


def test_a_429_with_retry_after_is_waited_and_the_same_batch_is_resent_with_the_same_key(instantly_fake, clock):
    instantly_fake.queue("429_retry_after", "ok")
    r = make(instantly_fake, clock).add_leads(rows(3), list_id="L1")[0]
    assert r.uploaded == 3 and clock.sleeps == [7.0]
    sent = instantly_fake.calls("/api/v2/leads/add")
    assert sent[0]["json"]["idempotency_key"] == sent[1]["json"]["idempotency_key"]


@pytest.mark.parametrize("seed", range(60))
def test_property_every_row_is_sent_once_in_a_bounded_batch_and_a_rerun_stores_nothing_new(instantly_fake, clock, seed):
    rng = random.Random(seed)
    pool = [f"p{rng.randint(0, 40)}@{rng.choice(['a.com', 'b.io', 'A.com'])}" for _ in range(rng.randint(1, 120))]
    data = [{"email": e, "first_name": "x"} for e in pool]
    size = rng.randint(1, 50)
    c = make(instantly_fake, clock)
    first = c.add_leads(data, list_id="L1", batch_size=size)
    sent_batches = [call["json"]["leads"] for call in instantly_fake.calls("/api/v2/leads/add")]
    assert sum(len(b) for b in sent_batches) == len(data) == sum(r.sent for r in first)
    assert all(1 <= len(b) <= size for b in sent_batches)
    assert [l["email"] for b in sent_batches for l in b] == pool, "rows were reordered or lost between batches"
    stored = sorted(instantly_fake.targets["L1"])
    assert stored == sorted({e.lower() for e in pool}), "what the vendor holds is not the unique lower case set of what was sent"
    assert sum(r.uploaded for r in first) == len(stored)
    effects = instantly_fake.effects
    c.add_leads(data, list_id="L1", batch_size=size)
    assert sorted(instantly_fake.targets["L1"]) == stored and instantly_fake.effects == effects


# ---- analytics -------------------------------------------------------------------------------------------------------------------------------------
def test_campaign_analytics_are_read_into_typed_rows(instantly_fake, clock):
    instantly_fake.analytics = load("campaigns_analytics.doc.json")
    (s,) = make(instantly_fake, clock).campaign_analytics()
    assert (s.campaign_id, s.status, s.contacted, s.sent, s.bounced, s.replies_unique, s.opportunities, s.opportunity_value) == ("01a26ce0-b902-7c3f-9364-0e560873f1e2", 1, 1200, 5000, 50, 280, 10, 1000.0)


def test_one_id_goes_as_id_and_several_as_repeated_ids_with_the_dates(instantly_fake, clock):
    instantly_fake.analytics = [{**load("campaigns_analytics.doc.json")[0], "campaign_id": cid} for cid in ("c1", "c2", "c3")]
    c = make(instantly_fake, clock)
    assert [s.campaign_id for s in c.campaign_analytics(["c2"], start_date="2026-12-01", end_date="2026-12-07")] == ["c2"]
    q = instantly_fake.calls("/api/v2/campaigns/analytics")[-1]["query"]
    assert q["id"] == ["c2"] and q["start_date"] == ["2026-12-01"] and q["end_date"] == ["2026-12-07"]
    assert sorted(s.campaign_id for s in c.campaign_analytics(["c1", "c3"])) == ["c1", "c3"]
    assert instantly_fake.calls("/api/v2/campaigns/analytics")[-1]["query"]["ids"] == ["c1", "c3"]


def test_an_analytics_row_with_a_missing_number_reads_as_zero_and_one_without_an_id_is_refused():
    s = parse_campaign_stats({"campaign_id": "c", "campaign_name": "n"})
    assert (s.sent, s.contacted, s.bounced, s.status) == (0, 0, 0, 0)
    with pytest.raises(VendorError):
        parse_campaign_stats({"campaign_name": "n"})


def test_a_workspace_with_no_campaigns_gives_an_empty_list(instantly_fake, clock):
    instantly_fake.analytics = []
    assert make(instantly_fake, clock).campaign_analytics() == []


# ---- the Unibox --------------------------------------------------------------------------------------------------------------------------------------
def email(i, **kw):
    base = load("emails_list.doc.json")["items"][0]
    return {**base, "id": f"e{i:04d}", "lead": f"lead{i}@x.com", "campaign_id": "C1", "ue_type": 2, **kw}


def test_replies_are_read_with_their_fields_and_the_documented_example_parses(instantly_fake, clock):
    instantly_fake.emails = load("emails_list.doc.json")["items"]
    (r,) = make(instantly_fake, clock).list_replies()
    assert (r.lead_email, r.subject, r.body_text, r.is_auto_reply, r.i_status, r.ai_interest_value) == ("jondoe@example.com", "Re: Your inquiry", "This is a test email", False, 1, 0.75)
    q = instantly_fake.calls("/api/v2/emails")[0]["query"]
    assert q["email_type"] == ["received"] and q["limit"] == ["100"]


def test_a_reply_with_only_html_is_read_as_text_and_the_sender_stands_in_for_a_missing_lead():
    r = parse_reply({"id": "x", "body": {"html": "Yes please<br/>call me"}, "from_address_email": "Bo@X.com", "is_auto_reply": 1})
    assert r.body_text.splitlines() == ["Yes please", "call me"] and r.lead_email == "bo@x.com" and r.is_auto_reply is True
    with pytest.raises(VendorError):
        parse_reply({"subject": "no id"})


def test_pages_are_followed_until_the_cursor_ends(instantly_fake, clock):
    instantly_fake.emails = [email(i) for i in range(25)]
    got = make(instantly_fake, clock).list_replies(page_size=10)
    assert [r.id for r in got] == [f"e{i:04d}" for i in range(25)] and len(instantly_fake.calls("/api/v2/emails")) == 3
    assert make(instantly_fake, clock).list_replies(page_size=10, max_pages=1) and len(make(instantly_fake, clock).list_replies(page_size=10, max_pages=2)) == 20
    with pytest.raises(ValueError):
        make(instantly_fake, clock).list_replies(page_size=101)


def test_the_campaign_filter_is_sent(instantly_fake, clock):
    instantly_fake.emails = [email(1), email(2, campaign_id="C2")]
    assert [r.id for r in make(instantly_fake, clock).list_replies(campaign_id="C2")] == ["e0002"]


def test_the_twenty_calls_a_minute_limit_is_kept_by_waiting_so_the_vendor_never_answers_429(instantly_fake, clock):
    instantly_fake.emails = [email(i) for i in range(50)]
    got = make(instantly_fake, clock).list_replies(page_size=1, max_pages=50)
    assert len(got) == 50
    statuses = [call["status"] for call in instantly_fake.calls("/api/v2/emails")]
    assert statuses == [200] * 50, "the client exceeded 20 calls a minute"
    assert sum(clock.sleeps) >= 120, "50 calls at 20 a minute need two full waits"


def test_a_429_from_the_unibox_is_waited_by_its_retry_after(instantly_fake, clock):
    instantly_fake.emails = [email(1)]
    instantly_fake.queue("429_retry_after")
    assert len(make(instantly_fake, clock).list_replies()) == 1 and clock.sleeps[0] == 7.0


def test_lead_labels_carry_the_positive_negative_neutral_meaning(instantly_fake, clock):
    instantly_fake.labels = load("lead_labels.doc.json")["items"]
    (label,) = make(instantly_fake, clock).lead_labels()
    assert (label.label, label.interest_status_label, label.interest_status) == ("Hot Lead", "positive", 1)


def test_the_documented_status_tables_are_complete():
    assert ins.INTEREST_STATUS[1] == "Interested" and ins.INTEREST_STATUS[-1] == "Not Interested" and len(ins.INTEREST_STATUS) == 9
    assert ins.CAMPAIGN_STATUS[-2] == "Bounce Protect" and len(ins.CAMPAIGN_STATUS) == 8


def test_the_documented_bulk_add_answer_parses_into_a_batch_result():
    result = ins.BatchResult(index=0, sent=10)
    Instantly._read_batch(load("leads_add_response.doc.json"), result)
    assert (result.uploaded, result.in_blocklist, result.invalid_email, result.incomplete, result.skipped) == (7, 1, 1, 1, 1) and len(result.created_ids) == 1
    with pytest.raises(VendorError):
        Instantly._read_batch({"status": "error"}, result)


def test_the_key_is_in_no_error_text_and_a_stand_in_url_left_in_a_config_cannot_reach_a_live_host(instantly_fake, clock):
    bad = make(instantly_fake, clock, env={"INSTANTLY_KEY": "wrong-key-value"})
    with pytest.raises(VendorError) as exc:
        bad.create_lead_list("x")
    assert "wrong-key-value" not in str(exc.value) + repr(bad)
    with pytest.raises(Exception, match="OUTBOUND_LIVE"):
        Instantly("k" * 10, "https://api.instantly.ai/api/v2")
