from __future__ import annotations

import base64
import json
import random
import urllib.request

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

from outbound import webhooks
from outbound.highlevel import Ledger
from outbound.http import ConfigError, VendorError
from outbound.sendgrid import SendGrid, opted_out
from outbound.suppression import Suppression

from .fakes._base import FakeClock
from .fakes.sendgrid import KEY, FakeSendGrid

SENDER = "hello@brightleaf.example"


@pytest.fixture
def fake():
    server = FakeSendGrid().start()
    # positive control: a valid send built with none of the package's code is accepted, so a refusal later means something
    body = json.dumps({"personalizations": [{"to": [{"email": "control@x.example"}]}], "from": {"email": SENDER}, "subject": "s", "content": [{"type": "text/plain", "value": "t"}]}).encode()
    req = urllib.request.Request(server.base + "/v3/mail/send", data=body, headers={"Authorization": f"Bearer {KEY}", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=5) as res:
        assert res.status == 202
    server.reset()
    yield server
    server.stop()


def client(fake, clock=None) -> SendGrid:
    clock = clock or FakeClock()
    return SendGrid(KEY, fake.base, sleep=clock.sleep)


def send(sg, to, sup, **kw):
    kw.setdefault("subject", "Hello")
    kw.setdefault("text", "A short note.")
    return sg.send(to, sender=SENDER, suppression=sup, **kw)


def test_a_clean_address_is_sent_with_the_documented_body(fake):
    out = send(client(fake), "Jane@Acme.example", Suppression(), custom_args={"campaign": "spring"})
    assert (out.status, out.message_id) == ("sent", "msg-1")
    body = fake.sent[0]
    assert body["personalizations"] == [{"to": [{"email": "jane@acme.example"}], "custom_args": {"campaign": "spring"}}]
    assert body["from"] == {"email": SENDER} and body["subject"] == "Hello"
    assert body["content"] == [{"type": "text/plain", "value": "A short note."}]


def test_a_dynamic_template_carries_its_data_and_no_subject(fake):
    client(fake).send("a@acme.example", sender=SENDER, suppression=Suppression(), template_id="d-abc", template_data={"first_name": "Ana"})
    body = fake.sent[0]
    assert body["template_id"] == "d-abc" and body["personalizations"][0]["dynamic_template_data"] == {"first_name": "Ana"}
    assert "subject" not in body and "content" not in body


def test_our_own_list_stops_a_send_before_any_request(fake):
    out = send(client(fake), "no@acme.example", Suppression(["@acme.example"]))
    assert (out.status, out.reason) == ("suppressed", "our_list")
    assert fake.requests == []


@pytest.mark.parametrize("where", ["unsubscribed", "bounced"])
def test_sendgrids_own_suppression_stops_a_send_and_is_copied_to_ours(fake, where):
    getattr(fake, where).add("gone@acme.example")
    sup = Suppression()
    out = send(client(fake), "gone@acme.example", sup)
    assert (out.status, out.reason) == ("suppressed", where)
    assert fake.sent == [] and sup.matches("gone@acme.example") == "address"


def test_a_server_error_on_send_is_reported_and_never_repeated(fake):
    fake.queue("ok", "ok", "500")
    with pytest.raises(VendorError) as err:
        send(client(fake), "a@acme.example", Suppression())
    assert err.value.kind == "server" and "not sent again" in str(err.value)
    assert len(fake.calls("/v3/mail/send")) == 1
    assert KEY not in str(err.value)


def test_a_rate_limit_waits_and_then_sends_once(fake):
    clock = FakeClock()
    fake.queue("ok", "ok", "429")
    out = send(client(fake, clock), "a@acme.example", Suppression())
    assert out.status == "sent" and clock.sleeps == [2.0] and len(fake.sent) == 1


def test_a_bad_recipient_or_an_empty_message_is_refused(fake):
    sg = client(fake)
    with pytest.raises(ConfigError):
        send(sg, "not-an-address", Suppression())
    with pytest.raises(ConfigError):
        sg.send("a@acme.example", sender=SENDER, suppression=Suppression(), subject="only a subject")
    assert fake.requests == []


# ---- the signed event webhook ----------------------------------------------------------------------------------------------------
def keypair():
    private = ec.generate_private_key(ec.SECP256R1())
    pem = private.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode()
    return private, "".join(pem.split("\n")[1:-2])  # the body of the PEM, which is what the settings page shows


def signed(private, raw: bytes, ts: str = "1700000000") -> dict[str, str]:
    sig = base64.b64encode(private.sign(ts.encode() + raw, ec.ECDSA(hashes.SHA256()))).decode()
    return {"X-Twilio-Email-Event-Webhook-Signature": sig, "X-Twilio-Email-Event-Webhook-Timestamp": ts}


def receiver(tmp_path, public: str, sup: Suppression) -> webhooks.Receiver:
    return webhooks.Receiver("sendgrid", public, Ledger(str(tmp_path / "ledger.db")), sup)


EVENTS = [
    {"email": "hard@acme.example", "event": "bounce", "type": "bounce"},
    {"email": "soft@acme.example", "event": "bounce", "type": "blocked"},
    {"email": "Spam@Acme.example", "event": "spamreport"},
    {"email": "bye@acme.example", "event": "unsubscribe"},
    {"email": "group@acme.example", "event": "group_unsubscribe"},
    {"email": "ok@acme.example", "event": "delivered"},
]


def test_signed_events_suppress_hard_bounces_reports_and_unsubscribes_only(tmp_path):
    private, public = keypair()
    sup = Suppression()
    raw = json.dumps(EVENTS).encode()
    status, body = receiver(tmp_path, public, sup).handle(signed(private, raw), raw)
    assert (status, body["suppressed"], body["events"]) == (200, 4, 6)
    assert sup.entries() == ["bye@acme.example", "group@acme.example", "hard@acme.example", "spam@acme.example"]


@pytest.mark.parametrize("breakage", ["body", "timestamp", "other key", "no header", "not base64"])
def test_an_event_delivery_that_does_not_verify_changes_nothing(tmp_path, breakage):
    private, public = keypair()
    sup = Suppression()
    raw = json.dumps(EVENTS).encode()
    headers = signed(private, raw)
    if breakage == "body":
        raw = raw.replace(b"hard@", b"evil@")
    elif breakage == "timestamp":
        headers["X-Twilio-Email-Event-Webhook-Timestamp"] = "1700000001"
    elif breakage == "other key":
        headers = signed(keypair()[0], raw)
    elif breakage == "no header":
        del headers["X-Twilio-Email-Event-Webhook-Signature"]
    else:
        headers["X-Twilio-Email-Event-Webhook-Signature"] = "!!!"
    status, _ = receiver(tmp_path, public, sup).handle(headers, raw)
    assert status == 401 and len(sup) == 0


def test_a_signed_body_that_is_not_a_list_is_refused(tmp_path):
    private, public = keypair()
    raw = b'{"email": "a@acme.example", "event": "unsubscribe"}'
    status, body = receiver(tmp_path, public, Suppression()).handle(signed(private, raw), raw)
    assert (status, body["error"]) == (400, "not_a_list_of_events")


def test_an_unreadable_verification_key_is_our_fault_so_sendgrid_retries(tmp_path):
    raw = b"[]"
    headers = {"X-Twilio-Email-Event-Webhook-Signature": "AAAA", "X-Twilio-Email-Event-Webhook-Timestamp": "1"}
    status, body = receiver(tmp_path, "not a key", Suppression()).handle(headers, raw)
    assert (status, body["error"]) == (500, "receiver_misconfigured")


def test_random_histories_never_send_to_an_address_that_said_no(fake, tmp_path):
    """Seeded worlds: events arrive (some repeated, some tampered), SendGrid's own lists change, sends happen in between."""
    private, public = keypair()
    for seed in range(12):
        rng = random.Random(seed)
        fake.reset()
        sup = Suppression()
        (tmp_path / str(seed)).mkdir()
        box = receiver(tmp_path / str(seed), public, sup)
        sg = client(fake)
        people = [f"p{i}@acme{i % 3}.example" for i in range(6)]
        said_no: set[str] = set()
        for _ in range(60):
            who = rng.choice(people)
            step = rng.choice(["send", "send", "event", "event", "vendor"])
            if step == "vendor":
                rng.choice([fake.unsubscribed, fake.bounced]).add(who)
                said_no.add(who)
            elif step == "event":
                kind, extra = rng.choice([("bounce", {"type": "bounce"}), ("bounce", {"type": "blocked"}), ("spamreport", {}), ("unsubscribe", {}), ("group_unsubscribe", {}), ("delivered", {}), ("open", {})])
                event = {"email": who.upper() if rng.random() < 0.3 else who, "event": kind, **extra}
                raw = json.dumps([event] * rng.choice([1, 2])).encode()
                headers = signed(private, raw)
                tampered = rng.random() < 0.15
                status, _ = box.handle(headers, raw + b" " if tampered else raw)
                assert status == (401 if tampered else 200)
                if not tampered and opted_out(event):
                    said_no.add(who)
            else:
                before = len(fake.sent)
                out = send(sg, who, sup)
                assert (out.status == "suppressed") == (who in said_no), (seed, who, out)
                assert len(fake.sent) - before == (0 if who in said_no else 1)
