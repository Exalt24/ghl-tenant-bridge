"""Receive a reply or unsubscribe event from Smartlead, Acquisity or SendGrid and act on it once.

Order of work for every delivery, and the status each stop answers (a vendor retries anything that is not a 2xx):
    1. the signature over the exact raw bytes, with a timestamp inside the tolerance either way   -> 401 on any failure, nothing parsed
    2. the JSON                                                                                   -> 400
    3. an Acquisity `endpoint.verification` event: echo its one-time code                         -> 200 {"challenge": ...}
    4. a reply: triage it, then route it through the same ledger and suppression list as Instantly replies   -> 200, or 500 when routing failed
    5. an unsubscribe (or a reply from a do-not-contact thread): add it to the suppression list     -> 200
    6. anything else                                                                              -> 200, ignored
A second delivery of the same reply finds its ledger row and does nothing; a failure before the ledger row is written is a 500, so the vendor sends it again.

Smartlead signs in the Standard Webhooks way (headers webhook-id, webhook-timestamp, webhook-signature `v1,<base64>` over `id.timestamp.body`, key = the
base64 bytes after `whsec_`). Acquisity signs `t=<unix>,v1=<hex hmac_sha256(t.body)>` in X-Acquisity-Signature; that its key is the secret string as shown is
ASSUMED (contracts/acquisity/SOURCE.md). SendGrid signs a list of events with ECDSA (see sendgrid.py); its retries carry the same signature and
putting an address on a list twice changes nothing, so no time window is applied to it.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import threading
import time
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable

from . import sendgrid
from .highlevel import HighLevel, Ledger, route_replies
from .http import LOCAL_HOSTS, ConfigError, VendorError
from .instantly import Reply
from .suppression import Suppression

TOLERANCE_S = 300  # five minutes, both ways
MAX_BODY_BYTES = 1024 * 1024
MAX_DRAIN_BYTES = 8 * MAX_BODY_BYTES  # how much of a refused body is read and thrown away
VENDORS = ("smartlead", "acquisity", "sendgrid")


class WebhookError(Exception):
    """A delivery that must not be acted on. `reason` is a short word and never holds the body or the secret."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _lower(headers: dict[str, str]) -> dict[str, str]:
    return {k.lower(): v for k, v in headers.items()}


def _fresh(ts: str, now: float, tolerance: int) -> None:
    try:
        stamp = int(ts)
    except (TypeError, ValueError):
        raise WebhookError("timestamp") from None
    if abs(now - stamp) > tolerance:
        raise WebhookError("stale")


def verify_smartlead(secret: str, headers: dict[str, str], raw: bytes, *, now: float, tolerance: int = TOLERANCE_S) -> None:
    h = _lower(headers)
    msg_id, ts, sig = h.get("webhook-id"), h.get("webhook-timestamp"), h.get("webhook-signature")
    if not msg_id or not ts or not sig:
        raise WebhookError("missing_headers")
    if not secret.startswith("whsec_"):
        raise ConfigError("a Smartlead signing secret starts with whsec_")
    try:
        key = base64.b64decode(secret[len("whsec_") :], validate=True)
    except (binascii.Error, ValueError):
        raise ConfigError("the Smartlead signing secret is not base64 after whsec_") from None
    _fresh(ts, now, tolerance)
    want = base64.b64encode(hmac.new(key, f"{msg_id}.{ts}.".encode() + raw, hashlib.sha256).digest()).decode()
    candidates = [part.split(",", 1)[1] for part in sig.split() if part.startswith("v1,") and "," in part]
    if not any(hmac.compare_digest(want, c) for c in candidates):
        raise WebhookError("signature")


def verify_acquisity(secret: str, headers: dict[str, str], raw: bytes, *, now: float, tolerance: int = TOLERANCE_S) -> None:
    sig = _lower(headers).get("x-acquisity-signature")
    if not sig:
        raise WebhookError("missing_headers")
    parts = dict()
    v1: list[str] = []
    for piece in sig.split(","):
        k, _, v = piece.strip().partition("=")
        if k == "v1":
            v1.append(v)
        elif k:
            parts[k] = v
    if "t" not in parts or not v1:
        raise WebhookError("malformed_signature")
    _fresh(parts["t"], now, tolerance)
    want = hmac.new(secret.encode("utf-8"), f"{parts['t']}.".encode() + raw, hashlib.sha256).hexdigest()
    if not any(hmac.compare_digest(want, c) for c in v1):
        raise WebhookError("signature")


def verify_sendgrid(public_key: str, headers: dict[str, str], raw: bytes) -> None:
    h = _lower(headers)
    sig, ts = h.get(sendgrid.SIGNATURE_HEADER), h.get(sendgrid.TIMESTAMP_HEADER)
    if not sig or not ts:
        raise WebhookError("missing_signature")
    if not sendgrid.signature_is_valid(public_key, sig, ts, raw):
        raise WebhookError("signature")


def verify(vendor: str, secret: str, headers: dict[str, str], raw: bytes, *, now: float, tolerance: int = TOLERANCE_S) -> None:
    if vendor == "smartlead":
        verify_smartlead(secret, headers, raw, now=now, tolerance=tolerance)
    elif vendor == "acquisity":
        verify_acquisity(secret, headers, raw, now=now, tolerance=tolerance)
    elif vendor == "sendgrid":
        verify_sendgrid(secret, headers, raw)
    else:
        raise ConfigError(f"vendor must be one of {', '.join(VENDORS)}")


# ---- signing, for tests and for a hand run against your own receiver -----------------------------------------------------------------------
def sign_smartlead(secret: str, msg_id: str, ts: int, raw: bytes) -> dict[str, str]:
    key = base64.b64decode(secret[len("whsec_") :])
    digest = base64.b64encode(hmac.new(key, f"{msg_id}.{ts}.".encode() + raw, hashlib.sha256).digest()).decode()
    return {"webhook-id": msg_id, "webhook-timestamp": str(ts), "webhook-signature": f"v1,{digest}"}


def sign_acquisity(secret: str, ts: int, raw: bytes) -> dict[str, str]:
    digest = hmac.new(secret.encode("utf-8"), f"{ts}.".encode() + raw, hashlib.sha256).hexdigest()
    return {"X-Acquisity-Signature": f"t={ts},v1={digest}"}


# ---- payload to Reply -------------------------------------------------------------------------------------------------------------------
def _s(value: Any) -> str:
    return value if isinstance(value, str) else ""


def smartlead_reply(payload: dict[str, Any]) -> Reply:
    msg = payload.get("reply_message") if isinstance(payload.get("reply_message"), dict) else {}
    ident = _s(msg.get("message_id")) or _s(payload.get("stats_id"))
    lead = _s(payload.get("from_email")).strip().lower()
    if not ident or not lead:
        raise WebhookError("incomplete_reply")
    text = _s(msg.get("text")) or _s(payload.get("preview_text")) or _s(payload.get("reply_body"))
    return Reply(
        id=f"smartlead:{ident}", thread_id=None, lead_email=lead, from_email=lead, campaign_id=str(payload["campaign_id"]) if payload.get("campaign_id") is not None else None,
        subject=_s(payload.get("subject")) or _s(msg.get("subject")), body_text=text, is_auto_reply=False, i_status=None, ai_interest_value=None, timestamp_email=_s(payload.get("time_replied")),
    )


def acquisity_reply(envelope: dict[str, Any]) -> tuple[Reply, bool]:
    """The reply and whether its thread or sender is on the vendor's do-not-contact list."""
    data = envelope.get("data") if isinstance(envelope.get("data"), dict) else {}
    lead = data.get("lead") if isinstance(data.get("lead"), dict) else {}
    campaign = data.get("campaign") if isinstance(data.get("campaign"), dict) else {}
    ident = _s(data.get("messageId")) or _s(envelope.get("id"))
    email = _s(lead.get("email")).strip().lower()
    if not ident or not email:
        raise WebhookError("incomplete_reply")
    reply = Reply(
        id=f"acquisity:{ident}", thread_id=_s(data.get("threadId")) or None, lead_email=email, from_email=email, campaign_id=_s(campaign.get("id")) or None,
        subject=_s(data.get("subject")), body_text=_s(data.get("text")), is_auto_reply=data.get("isAutoReply") is True or data.get("isOutOfOffice") is True,
        i_status=None, ai_interest_value=None, timestamp_email=_s(data.get("occurredAt")),
    )
    return reply, data.get("isDnc") is True


# ---- one delivery -------------------------------------------------------------------------------------------------------------------------
@dataclass
class Receiver:
    vendor: str
    secret: str
    ledger: Ledger
    suppression: Suppression
    highlevel: HighLevel | None = None
    clock: Callable[[], float] = time.time
    tolerance: int = TOLERANCE_S
    on_change: Callable[[], None] | None = None  # called after a delivery changed the suppression list, to save it

    def handle(self, headers: dict[str, str], raw: bytes) -> tuple[int, dict[str, Any]]:
        try:
            verify(self.vendor, self.secret, headers, raw, now=self.clock(), tolerance=self.tolerance)
        except WebhookError as exc:
            return 401, {"error": exc.reason}
        except ConfigError:
            return 500, {"error": "receiver_misconfigured"}  # our secret is wrong, so the vendor must retry later, not give up
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return 400, {"error": "not_json"}
        if self.vendor == "sendgrid":
            return self._sendgrid(payload)
        if not isinstance(payload, dict):
            return 400, {"error": "not_an_object"}
        try:
            return self._act(payload)
        except WebhookError as exc:
            return 400, {"error": exc.reason}
        except VendorError as exc:
            return 500, {"error": exc.kind}

    def _sendgrid(self, events: Any) -> tuple[int, dict[str, Any]]:
        if not isinstance(events, list) or not all(isinstance(e, dict) for e in events):
            return 400, {"error": "not_a_list_of_events"}
        added = sum(self._suppress(email) for email in map(sendgrid.opted_out, events) if email)
        return 200, {"ok": True, "events": len(events), "suppressed": added}

    def _suppress(self, email: str) -> bool:
        added = self.suppression.add(email)
        if added and self.on_change:
            self.on_change()
        return added

    def _route(self, reply: Reply) -> tuple[int, dict[str, Any]]:
        summary = route_replies([reply], ledger=self.ledger, suppression=self.suppression, highlevel=self.highlevel)
        if summary.suppressed and self.on_change:
            self.on_change()
        if summary.failed:
            return 500, {"error": "routing_failed"}
        return 200, {"ok": True, "categories": summary.by_category, "already_done": summary.already_done}

    def _act(self, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        if self.vendor == "smartlead":
            event = _s(payload.get("event_type"))
            if event == "EMAIL_REPLY":
                return self._route(smartlead_reply(payload))
            if event == "LEAD_UNSUBSCRIBED":
                email = _s(payload.get("lead_email")).strip().lower()
                if not email:
                    raise WebhookError("incomplete_unsubscribe")
                return 200, {"ok": True, "suppressed": self._suppress(email)}
            return 200, {"ignored": event}
        event = _s(payload.get("event"))
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        if event == "endpoint.verification":
            challenge = data.get("challenge")
            if not isinstance(challenge, str) or not challenge:
                raise WebhookError("no_challenge")
            return 200, {"challenge": challenge}
        if event == "inbox.reply.received":
            reply, dnc = acquisity_reply(payload)
            if dnc:
                self._suppress(reply.lead_email)
                self.ledger.claim(reply.id, "do_not_contact")
                self.ledger.update(reply.id, state="done", reason="suppressed")
                return 200, {"ok": True, "suppressed": True}
            return self._route(reply)
        return 200, {"ignored": event}


# ---- a small HTTP receiver ---------------------------------------------------------------------------------------------------------------
def make_server(receiver: Receiver, host: str = "127.0.0.1", port: int = 0, *, live: bool = False) -> ThreadingHTTPServer:
    if host not in LOCAL_HOSTS and not live:
        raise ConfigError("the receiver binds only to this machine unless OUTBOUND_LIVE is 1")
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args: Any) -> None:
            return

        def _reply(self, status: int, body: dict[str, Any]) -> None:
            data = json.dumps(body).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self) -> None:  # noqa: N802
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                return self._reply(400, {"error": "length"})
            if length < 0:
                # read(-1) would take everything until the sender closes, past the size limit and before the signature check
                self.close_connection = True
                return self._reply(400, {"error": "length"})
            if length > MAX_BODY_BYTES:
                # Closing with the body unread breaks the sender's pipe before it can read the 413.
                self.close_connection = True
                left = min(length, MAX_DRAIN_BYTES)
                while left and (chunk := self.rfile.read(min(left, 65536))):
                    left -= len(chunk)
                return self._reply(413, {"error": "too_large"})
            raw = self.rfile.read(length) if length else b""
            with lock:  # one delivery at a time: the ledger and the suppression list are plain files
                status, body = receiver.handle({k: v for k, v in self.headers.items()}, raw)
            self._reply(status, body)

        def do_GET(self) -> None:  # noqa: N802
            self._reply(405, {"error": "post_only"})

    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    return server
