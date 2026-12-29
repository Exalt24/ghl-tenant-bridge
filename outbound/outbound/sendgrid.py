"""SendGrid v3: send one message to an address nobody has said no for, and read the signed Event Webhook back into the do-not-email list.

Where each rule comes from is in contracts/sendgrid/SOURCE.md. Rules, each with a test:
- Before a send the address is looked up in our own list, then in SendGrid's global unsubscribes and its bounces. A hit means no send, and a
  hit on SendGrid's side is copied into our list so the other senders see it too.
- `POST /v3/mail/send` is repeated only after a 429, which means it was not accepted. After a 5xx or a lost reply the message may already be on
  its way, so it is reported and left alone: the shared retry loop is not used for it.
- The webhook signature is ECDSA with SHA-256 over the timestamp followed by the exact raw bytes. Nothing is parsed before it passes.
- A hard bounce, a spam report or any unsubscribe puts the address on the list. A block (a soft bounce) does not.
"""

from __future__ import annotations

import base64
import os
import urllib.parse
from dataclasses import dataclass
from typing import Any

from . import emails, redact
from .http import ApiClient, ConfigError, HttpFailure, VendorError, retry_after_seconds
from .suppression import Suppression

BASE_URL = "https://api.sendgrid.com"
SIGNATURE_HEADER = "x-twilio-email-event-webhook-signature"
TIMESTAMP_HEADER = "x-twilio-email-event-webhook-timestamp"
OPT_OUT_EVENTS = {"spamreport", "unsubscribe", "group_unsubscribe"}


@dataclass
class Sent:
    status: str  # "sent" or "suppressed"
    reason: str = ""  # why nothing was sent: our_list, unsubscribed, bounced
    message_id: str = ""


class SendGrid(ApiClient):
    vendor = "sendgrid"

    def __init__(self, api_key: str, base_url: str = BASE_URL, **kw: Any) -> None:
        super().__init__(base_url, **kw)
        if not api_key:
            raise ConfigError("the SendGrid key is empty")
        redact.register(api_key)
        self._auth = {"Authorization": f"Bearer {api_key}"}

    @classmethod
    def from_env(cls, *, api_key_env: str, base_url: str = BASE_URL, **kw: Any) -> "SendGrid":
        key = os.environ.get(api_key_env, "")
        if not key:
            raise ConfigError(f"the environment variable {api_key_env} is not set")
        return cls(key, base_url, **kw)

    def _read(self, path: str) -> Any:
        res = self.request("GET", path, headers=self._auth)
        if res.status in (401, 403):
            raise VendorError("auth", self.vendor, f"http {res.status}")
        if res.status != 200:
            raise VendorError("bad_request", self.vendor, f"http {res.status}")
        try:
            return res.json()
        except ValueError:
            raise VendorError("bad_response", self.vendor, "not JSON") from None

    def refused_by_vendor(self, email: str) -> str | None:
        """`unsubscribed`, `bounced` or None, as SendGrid's own suppression lists have it."""
        quoted = urllib.parse.quote(email, safe="")
        unsubscribed = self._read(f"/v3/asm/suppressions/global/{quoted}")
        if not isinstance(unsubscribed, dict):
            raise VendorError("bad_response", self.vendor, "the global suppression answer is not an object")
        if unsubscribed.get("recipient_email"):
            return "unsubscribed"
        bounces = self._read(f"/v3/suppression/bounces/{quoted}")
        if not isinstance(bounces, list):
            raise VendorError("bad_response", self.vendor, "the bounce answer is not a list")
        return "bounced" if bounces else None

    def send(
        self, to: str, *, sender: str, suppression: Suppression, subject: str = "", text: str = "",
        template_id: str = "", template_data: dict[str, Any] | None = None, custom_args: dict[str, str] | None = None,
    ) -> Sent:
        address = emails.normalise(to)
        if emails.syntax_problem(address) is not None:
            raise ConfigError("the recipient is not an email address")
        if not template_id and not (subject and text):
            raise ConfigError("a message needs a template id, or a subject and a text")
        if suppression.matches(address):
            return Sent("suppressed", "our_list")
        refused = self.refused_by_vendor(address)
        if refused:
            suppression.add(address)
            return Sent("suppressed", refused)
        person: dict[str, Any] = {"to": [{"email": address}]}
        body: dict[str, Any] = {"personalizations": [person], "from": {"email": sender}}
        if template_id:
            body["template_id"] = template_id
            person["dynamic_template_data"] = template_data or {}
        else:
            body["subject"] = subject
            body["content"] = [{"type": "text/plain", "value": text}]
        if custom_args:
            person["custom_args"] = custom_args
        return self._post_once(body)

    def _post_once(self, body: dict[str, Any]) -> Sent:
        for attempt in range(self.max_tries):
            try:
                res = self.http.request("POST", self.base_url + "/v3/mail/send", headers=self._auth, json_body=body)
            except HttpFailure as exc:
                raise VendorError("transport", self.vendor, f"{exc.kind}; the message may have been accepted, so it is not sent again") from None
            if res.status == 202:
                return Sent("sent", message_id=res.headers.get("x-message-id", ""))
            if res.status == 429:
                wait = retry_after_seconds(res.headers)
                if attempt + 1 < self.max_tries:
                    self._wait(self._backoff(attempt) if wait is None else wait, "rate_limited")
                    continue
                raise VendorError("rate_limited", self.vendor, "still limited after the last try", retry_after=wait)
            if res.status >= 500:
                raise VendorError("server", self.vendor, f"http {res.status}; the message may have been accepted, so it is not sent again")
            raise VendorError("auth" if res.status in (401, 403) else "bad_request", self.vendor, f"http {res.status}")
        raise VendorError("rate_limited", self.vendor, "no try was allowed")


def load_public_key(public_key: str) -> Any:
    """The verification key from Mail Settings, in the form SendGrid's own helper reads it (a PEM body without its two lines)."""
    try:
        from cryptography.hazmat.primitives.serialization import load_pem_public_key
    except ImportError:
        raise ConfigError("verifying SendGrid events needs the cryptography package (pip install cryptography)") from None
    try:
        return load_pem_public_key(f"-----BEGIN PUBLIC KEY-----\n{public_key.strip()}\n-----END PUBLIC KEY-----\n".encode("ascii"))
    except ValueError:
        raise ConfigError("the SendGrid verification key cannot be read") from None


def signature_is_valid(public_key: str, signature: str, timestamp: str, raw: bytes) -> bool:
    key = load_public_key(public_key)
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec

    try:
        key.verify(base64.b64decode(signature, validate=True), timestamp.encode("utf-8") + raw, ec.ECDSA(hashes.SHA256()))
    except (InvalidSignature, ValueError):
        return False
    return True


def opted_out(event: dict[str, Any]) -> str | None:
    """The address an event says must not be emailed again, or None."""
    kind = event.get("event")
    hard_bounce = kind == "bounce" and event.get("type") != "blocked"
    if not hard_bounce and kind not in OPT_OUT_EVENTS:
        return None
    email = event.get("email")
    return emails.normalise(email) if isinstance(email, str) and email else None
