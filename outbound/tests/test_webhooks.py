"""The webhook receiver: signatures over the raw bytes, the clock window, one action per reply, unsubscribes into the suppression list, and a seeded property run
over duplicated, tampered, stale and failing deliveries."""

from __future__ import annotations

import base64
import http.client
import json
import random
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from outbound import webhooks as wh
from outbound.highlevel import HighLevel, Ledger
from outbound.http import ConfigError, VendorError
from outbound.suppression import Suppression

from .conftest import ENV
from .fakes.highlevel import LOCATION

NOW = 1_800_000_000.0
SL_SECRET = "whsec_" + base64.b64encode(b"smartlead-test-signing-key-0001!").decode()
AQ_SECRET = "acq-test-signing-secret-0001"
CONTRACTS = Path(__file__).resolve().parent.parent / "contracts"


def load(vendor, name):
    return json.loads((CONTRACTS / vendor / name).read_text(encoding="utf-8"))


def sl_delivery(payload, *, secret=SL_SECRET, ts=NOW, msg_id="msg_1"):
    raw = json.dumps(payload).encode()
    return wh.sign_smartlead(secret, msg_id, int(ts), raw), raw


def aq_delivery(payload, *, secret=AQ_SECRET, ts=NOW):
    raw = json.dumps(payload).encode()
    return wh.sign_acquisity(secret, int(ts), raw), raw


def sl_reply(i=1, text="Yes, sounds good. Can we talk this week?", email=None):
    p = load("smartlead", "webhook_email_reply.doc.json")
    p["reply_message"] = {**p["reply_message"], "message_id": f"<reply-{i}@example.com>", "text": text}
    p["from_email"] = email or f"lead{i}@example.com"
    return p


def aq_reply(i=1, text="Yes, sounds good. Can we talk this week?", email=None, **data):
    p = load("acquisity", "webhook_reply.doc.json")
    p["id"] = f"inbox.reply.received:{i}"
    p["data"] = {**p["data"], "messageId": f"m{i}", "text": text, "lead": {**p["data"]["lead"], "email": email or f"lead{i}@example.com"}, **data}
    return p


class Stub:
    """A HighLevel stand-in for the property run: counts what it was asked and fails on demand."""

    def __init__(self):
        self.fail = False
        self.opportunities: set[str] = set()
        self.calls = 0

    def upsert_contact(self, email):
        self.calls += 1
        if self.fail:
            raise VendorError("server", "highlevel")
        return f"c-{email}", True

    def create_opportunity(self, contact_id, name):
        if self.fail:
            raise VendorError("server", "highlevel")
        created = contact_id not in self.opportunities
        self.opportunities.add(contact_id)
        return f"o-{contact_id}", created


def receiver(vendor, tmp_path, hl=None, **kw):
    saved = []
    r = wh.Receiver(vendor, SL_SECRET if vendor == "smartlead" else AQ_SECRET, Ledger(tmp_path / "routed.db"), Suppression(), hl, clock=lambda: NOW, on_change=lambda: saved.append(1), **kw)
    r.saved = saved
    return r


# ---- signatures ------------------------------------------------------------------------------------------------------------------------------
def test_a_good_smartlead_signature_passes_and_each_way_of_breaking_it_is_refused():
    h, raw = sl_delivery({"event_type": "EMAIL_REPLY"})
    wh.verify_smartlead(SL_SECRET, h, raw, now=NOW)
    with pytest.raises(wh.WebhookError, match="signature"):
        wh.verify_smartlead(SL_SECRET, h, raw + b" ", now=NOW)  # the body changed by one byte
    with pytest.raises(wh.WebhookError, match="signature"):
        wh.verify_smartlead("whsec_" + base64.b64encode(b"another-key-another-key-another!").decode(), h, raw, now=NOW)
    with pytest.raises(wh.WebhookError, match="signature"):
        wh.verify_smartlead(SL_SECRET, {**h, "webhook-id": "msg_2"}, raw, now=NOW)  # the id is signed too
    for drop in ("webhook-id", "webhook-timestamp", "webhook-signature"):
        with pytest.raises(wh.WebhookError, match="missing_headers"):
            wh.verify_smartlead(SL_SECRET, {k: v for k, v in h.items() if k != drop}, raw, now=NOW)
    with pytest.raises(wh.WebhookError, match="timestamp"):
        wh.verify_smartlead(SL_SECRET, {**h, "webhook-timestamp": "yesterday"}, raw, now=NOW)


def test_the_clock_window_is_five_minutes_in_both_directions_for_both_vendors():
    for verifier, sign in ((wh.verify_smartlead, lambda ts, raw: wh.sign_smartlead(SL_SECRET, "m", ts, raw)), (wh.verify_acquisity, lambda ts, raw: wh.sign_acquisity(AQ_SECRET, ts, raw))):
        secret = SL_SECRET if verifier is wh.verify_smartlead else AQ_SECRET
        raw = b"{}"
        for offset, ok in ((0, True), (300, True), (-300, True), (301, False), (-301, False), (86400, False)):
            ts = int(NOW) - offset
            if ok:
                verifier(secret, sign(ts, raw), raw, now=NOW)
            else:
                with pytest.raises(wh.WebhookError, match="stale"):
                    verifier(secret, sign(ts, raw), raw, now=NOW)


def test_a_standard_webhooks_header_with_several_signatures_passes_when_any_one_matches():
    h, raw = sl_delivery({"a": 1})
    multi = {**h, "webhook-signature": "v1,AAAA " + h["webhook-signature"] + " v2,BBBB"}
    wh.verify_smartlead(SL_SECRET, multi, raw, now=NOW)
    with pytest.raises(wh.WebhookError, match="signature"):
        wh.verify_smartlead(SL_SECRET, {**h, "webhook-signature": "v1,AAAA v2,BBBB"}, raw, now=NOW)


def test_a_good_acquisity_signature_passes_and_each_way_of_breaking_it_is_refused():
    h, raw = aq_delivery({"event": "x"})
    wh.verify_acquisity(AQ_SECRET, h, raw, now=NOW)
    with pytest.raises(wh.WebhookError, match="signature"):
        wh.verify_acquisity(AQ_SECRET, h, raw + b"\n", now=NOW)
    with pytest.raises(wh.WebhookError, match="signature"):
        wh.verify_acquisity("another-secret", h, raw, now=NOW)
    with pytest.raises(wh.WebhookError, match="missing_headers"):
        wh.verify_acquisity(AQ_SECRET, {}, raw, now=NOW)
    for bad in ("v1=abc", "t=123", "garbage", "t=notanumber,v1=abc"):
        with pytest.raises(wh.WebhookError):
            wh.verify_acquisity(AQ_SECRET, {"X-Acquisity-Signature": bad}, raw, now=NOW)
    sig = h["X-Acquisity-Signature"]
    wh.verify_acquisity(AQ_SECRET, {"x-acquisity-signature": f"{sig},v1=0000"}, raw, now=NOW)  # a second v1 beside the right one


def test_re_serialised_json_does_not_verify_because_the_check_is_over_the_original_bytes():
    payload = {"event_type": "EMAIL_REPLY", "x": 1}
    raw = json.dumps(payload).encode()
    h = wh.sign_smartlead(SL_SECRET, "m", int(NOW), raw)
    wh.verify_smartlead(SL_SECRET, h, raw, now=NOW)
    with pytest.raises(wh.WebhookError):
        wh.verify_smartlead(SL_SECRET, h, json.dumps(payload, separators=(",", ":")).encode(), now=NOW)


def test_a_secret_in_the_wrong_shape_is_a_configuration_error_and_never_a_pass():
    h, raw = sl_delivery({"a": 1})
    for bad in ("plain-text", "whsec_***not-base64***"):
        with pytest.raises(ConfigError):
            wh.verify_smartlead(bad, h, raw, now=NOW)
    with pytest.raises(ConfigError):
        wh.verify("other", "s", {}, raw, now=NOW)


# ---- one delivery ----------------------------------------------------------------------------------------------------------------------------
def test_a_smartlead_reply_is_read_triaged_and_written_once_in_the_ledger(tmp_path):
    r = receiver("smartlead", tmp_path)
    h, raw = sl_delivery(sl_reply(1))
    status, body = r.handle(h, raw)
    assert status == 200 and body["categories"] == {"interested": 1} and body["already_done"] == 0
    row = r.ledger.get("smartlead:<reply-1@example.com>")
    assert row[1] == "interested" and row[2] == "skipped" and row[5] == "no highlevel configured"
    status, body = r.handle(h, raw)  # the vendor sent it again
    assert status == 200 and body["already_done"] == 1 and r.ledger.counts() == {"skipped": 1}


def test_a_reply_that_asks_to_stop_goes_to_the_suppression_list_and_the_list_is_saved(tmp_path):
    r = receiver("smartlead", tmp_path)
    h, raw = sl_delivery(sl_reply(2, text="Please remove me from your list", email="Gone@Example.com"))
    assert r.handle(h, raw)[0] == 200
    assert r.suppression.matches("gone@example.com") == "address" and r.saved == [1]


def test_a_smartlead_unsubscribe_event_suppresses_the_address_and_a_second_one_changes_nothing(tmp_path):
    r = receiver("smartlead", tmp_path)
    h, raw = sl_delivery(load("smartlead", "webhook_lead_unsubscribed.doc.json"))
    assert r.handle(h, raw) == (200, {"ok": True, "suppressed": True})
    assert r.handle(h, raw) == (200, {"ok": True, "suppressed": False}) and r.saved == [1]
    assert r.suppression.matches("owner@example.com") == "address"


def test_an_event_this_receiver_does_not_act_on_is_acknowledged_and_ignored(tmp_path):
    r = receiver("smartlead", tmp_path)
    h, raw = sl_delivery({"event_type": "EMAIL_OPEN", "campaign_id": 1})
    assert r.handle(h, raw) == (200, {"ignored": "EMAIL_OPEN"}) and r.ledger.counts() == {} and len(r.suppression) == 0


def test_a_bad_signature_is_a_401_and_nothing_is_written_or_parsed(tmp_path):
    r = receiver("smartlead", tmp_path)
    h, raw = sl_delivery(sl_reply(3))
    for headers, body in ((h, raw + b" "), ({**h, "webhook-timestamp": str(int(NOW) - 4000)}, raw), ({}, raw)):
        assert r.handle(headers, body)[0] == 401
    assert r.ledger.counts() == {} and len(r.suppression) == 0
    bad_json = b"{not json"
    assert r.handle(wh.sign_smartlead(SL_SECRET, "m", int(NOW), bad_json), bad_json) == (400, {"error": "not_json"})
    arr = b"[1]"
    assert r.handle(wh.sign_smartlead(SL_SECRET, "m", int(NOW), arr), arr) == (400, {"error": "not_an_object"})


def test_a_reply_missing_its_id_or_sender_is_a_400_and_a_wrong_receiver_secret_is_a_500_so_the_vendor_retries(tmp_path):
    r = receiver("smartlead", tmp_path)
    p = sl_reply(4)
    p["from_email"] = ""
    h, raw = sl_delivery(p)
    assert r.handle(h, raw) == (400, {"error": "incomplete_reply"})
    broken = wh.Receiver("smartlead", "not-a-whsec-secret", r.ledger, r.suppression, None, clock=lambda: NOW)
    h2, raw2 = sl_delivery(sl_reply(5))
    assert broken.handle(h2, raw2) == (500, {"error": "receiver_misconfigured"})


def test_an_interested_reply_creates_one_contact_and_one_opportunity_in_highlevel_and_a_retry_adds_none(tmp_path, ghl_fake, clock):
    ghl_fake.clock = clock
    hl = HighLevel.from_env(token_env="GHL_TOKEN", location_env="GHL_LOCATION", pipeline_env="GHL_PIPELINE", stage_env="GHL_STAGE", base_url=ghl_fake.base, env=ENV, sleep=clock.sleep)
    r = receiver("acquisity", tmp_path, hl)
    h, raw = aq_delivery(aq_reply(1, email="Owner@Example.com"))
    assert r.handle(h, raw)[0] == 200 and r.handle(h, raw)[0] == 200
    assert list(ghl_fake.contacts) == ["owner@example.com"] and len(ghl_fake.opportunities) == 1
    assert r.ledger.get("acquisity:m1")[2] == "done"


def test_when_highlevel_is_down_the_delivery_is_a_500_and_the_retry_finishes_the_job(tmp_path, ghl_fake, clock):
    ghl_fake.clock = clock
    hl = HighLevel.from_env(token_env="GHL_TOKEN", location_env="GHL_LOCATION", pipeline_env="GHL_PIPELINE", stage_env="GHL_STAGE", base_url=ghl_fake.base, env=ENV, sleep=clock.sleep)
    r = receiver("smartlead", tmp_path, hl)
    h, raw = sl_delivery(sl_reply(6))
    ghl_fake.queue("500", "500", "500", "500")
    assert r.handle(h, raw) == (500, {"error": "routing_failed"}) and r.ledger.get("smartlead:<reply-6@example.com>")[2] == "failed"
    assert r.handle(h, raw)[0] == 200 and r.ledger.get("smartlead:<reply-6@example.com>")[2] == "done" and len(ghl_fake.opportunities) == 1


# ---- acquisity specifics ----------------------------------------------------------------------------------------------------------------------
def test_the_verification_event_is_answered_with_the_same_code_only_when_it_is_signed(tmp_path):
    r = receiver("acquisity", tmp_path)
    p = load("acquisity", "webhook_verification.doc.json")
    h, raw = aq_delivery(p)
    assert r.handle(h, raw) == (200, {"challenge": "one-time-code-123"})
    assert r.handle({}, raw)[0] == 401
    h2, raw2 = aq_delivery({**p, "data": {}})
    assert r.handle(h2, raw2) == (400, {"error": "no_challenge"})


def test_an_acquisity_reply_from_a_do_not_contact_thread_is_suppressed_and_never_routed(tmp_path):
    r = receiver("acquisity", tmp_path, Stub())
    h, raw = aq_delivery(aq_reply(7, isDnc=True))
    assert r.handle(h, raw) == (200, {"ok": True, "suppressed": True})
    assert r.suppression.matches("lead7@example.com") == "address" and r.ledger.get("acquisity:m7")[2] == "done"


def test_an_acquisity_out_of_office_reply_is_flagged_so_it_is_not_treated_as_interest(tmp_path):
    r = receiver("acquisity", tmp_path, Stub())
    h, raw = aq_delivery(aq_reply(8, text="Yes, sounds good. Can we talk this week?", isOutOfOffice=True))
    status, body = r.handle(h, raw)
    assert status == 200 and body["categories"] == {"out_of_office": 1}
    reply, dnc = wh.acquisity_reply(aq_reply(9, isAutoReply=True))
    assert reply.is_auto_reply is True and dnc is False and reply.id == "acquisity:m9" and reply.campaign_id == "camp-1"


def test_the_reply_ids_of_the_two_vendors_cannot_collide_with_each_other_or_with_instantly_ids(tmp_path):
    a = wh.smartlead_reply(sl_reply(1)).id
    b = wh.acquisity_reply(aq_reply(1))[0].id
    assert a.startswith("smartlead:") and b.startswith("acquisity:") and a != b


# ---- the HTTP receiver -----------------------------------------------------------------------------------------------------------------------
def test_a_real_post_to_the_receiver_is_verified_routed_and_answered(tmp_path):
    r = receiver("smartlead", tmp_path)
    server = wh.make_server(r)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        url = f"http://127.0.0.1:{server.server_port}/hook"
        h, raw = sl_delivery(sl_reply(10))
        req = urllib.request.Request(url, data=raw, method="POST", headers={"Content-Type": "application/json", **h})
        with urllib.request.urlopen(req, timeout=5) as res:
            assert res.status == 200 and json.loads(res.read())["ok"] is True
        bad = urllib.request.Request(url, data=raw + b" ", method="POST", headers=h)
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(bad, timeout=5)
        assert exc.value.code == 401
        with pytest.raises(urllib.error.HTTPError) as exc2:
            urllib.request.urlopen(url, timeout=5)
        assert exc2.value.code == 405
        big = urllib.request.Request(url, data=b"x" * (7 * wh.MAX_BODY_BYTES), method="POST")
        with pytest.raises(urllib.error.HTTPError) as exc3:
            urllib.request.urlopen(big, timeout=5)
        assert exc3.value.code == 413
        assert r.ledger.counts() == {"skipped": 1}
    finally:
        server.shutdown()
        server.server_close()
        t.join(timeout=5)


def test_a_negative_content_length_is_refused_without_reading(tmp_path):
    server = wh.make_server(receiver("smartlead", tmp_path))
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
        conn.putrequest("POST", "/hook")
        conn.putheader("Content-Length", "-1")
        conn.endheaders()
        assert conn.getresponse().status == 400  # a receiver that reads to end of stream never answers
        conn.close()
    finally:
        server.shutdown()
        server.server_close()
        t.join(timeout=5)


def test_the_receiver_binds_only_to_this_machine_unless_live_is_set(tmp_path):
    r = receiver("smartlead", tmp_path)
    with pytest.raises(ConfigError, match="OUTBOUND_LIVE"):
        wh.make_server(r, host="0.0.0.0")


# ---- a seeded property run ---------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("seed", range(60))
def test_property_a_reply_is_acted_on_once_whatever_the_vendor_resends_corrupts_or_fails(tmp_path, seed):
    rng = random.Random(seed)
    vendor = rng.choice(["smartlead", "acquisity"])
    hl = Stub()
    r = receiver(vendor, tmp_path, hl)
    texts = {"yes": "Yes, sounds good. Can we talk this week?", "stop": "Please remove me from your list", "no": "No thanks, not interested", "ooo": "I am away from the office until Monday"}
    world = {}
    for i in range(rng.randint(2, 12)):
        kind = rng.choice(list(texts))
        email = f"lead{rng.randint(0, 5)}@example.com"
        world[i] = (kind, email)
    deliveries = []
    for i, (kind, email) in world.items():
        for _ in range(rng.randint(1, 3)):
            deliveries.append((i, kind, email))
    rng.shuffle(deliveries)
    good_applied = set()
    for i, kind, email in deliveries:
        payload = sl_reply(i, text=texts[kind], email=email) if vendor == "smartlead" else aq_reply(i, text=texts[kind], email=email)
        h, raw = sl_delivery(payload, msg_id=f"m{i}") if vendor == "smartlead" else aq_delivery(payload)
        corruption = rng.choice([None, None, None, "body", "stale", "unsigned"])
        hl.fail = rng.random() < 0.25
        before = (dict(r.ledger.counts()), len(r.suppression), set(hl.opportunities))
        if corruption == "body":
            raw += b" "
        elif corruption == "stale":
            h = wh.sign_smartlead(SL_SECRET, f"m{i}", int(NOW) - 5000, raw) if vendor == "smartlead" else wh.sign_acquisity(AQ_SECRET, int(NOW) - 5000, raw)
        elif corruption == "unsigned":
            h = {}
        status, _ = r.handle(h, raw)
        if corruption:
            assert status == 401, "a delivery that fails verification must be refused"
            assert (dict(r.ledger.counts()), len(r.suppression), set(hl.opportunities)) == before, "a refused delivery changed state"
        else:
            assert status in (200, 500)
            if status == 200:
                good_applied.add(i)
    hl.fail = False
    for i, kind, email in deliveries:  # the vendor keeps retrying the ones that were not acknowledged
        if i in good_applied:
            continue
        payload = sl_reply(i, text=texts[kind], email=email) if vendor == "smartlead" else aq_reply(i, text=texts[kind], email=email)
        h, raw = sl_delivery(payload, msg_id=f"m{i}") if vendor == "smartlead" else aq_delivery(payload)
        assert r.handle(h, raw)[0] == 200
        good_applied.add(i)
    interested = {f"c-{email}" for kind, email in world.values() if kind == "yes"}
    assert hl.opportunities == interested, "an interested lead got no opportunity, or someone who was not interested got one"
    stopped = {email for kind, email in world.values() if kind == "stop"}
    assert {e for e in r.suppression.entries()} == stopped
    ids = {f"smartlead:<reply-{i}@example.com>" if vendor == "smartlead" else f"acquisity:m{i}" for i in world}
    assert {row[0] for row in r.ledger.db.execute("SELECT reply_id FROM routed")} == ids
    assert set(r.ledger.counts()) <= {"done", "skipped"}, "a reply was left pending or failed after every retry"
