"""Stand-in for the SendGrid calls this package makes. Every rule is from contracts/sendgrid/SOURCE.md."""

from __future__ import annotations

from urllib.parse import unquote

from ._base import FakeVendor, Reply

KEY = "SG.stand-in-key-0123456789.abcdefghij"


class FakeSendGrid(FakeVendor):
    def __init__(self) -> None:
        super().__init__()
        self.reset_state()

    def reset_state(self) -> None:
        self.unsubscribed: set[str] = set()
        self.bounced: set[str] = set()
        self.sent: list[dict] = []

    def respond(self, method, path, query, headers, body, mode) -> Reply:
        if headers.get("authorization") != f"Bearer {KEY}":
            return Reply(401, {"errors": [{"message": "authorization required"}]})
        if mode == "429":
            return Reply(429, {"errors": [{"message": "too many requests"}]}, {"Retry-After": "2"})
        if mode == "500":
            return Reply(500, {"errors": [{"message": "boom"}]})
        if method == "GET" and path.startswith("/v3/asm/suppressions/global/"):
            email = unquote(path.rsplit("/", 1)[1])
            return Reply(200, {"recipient_email": email} if email in self.unsubscribed else {})
        if method == "GET" and path.startswith("/v3/suppression/bounces/"):
            email = unquote(path.rsplit("/", 1)[1])
            return Reply(200, [{"created": 1700000000, "email": email, "reason": "550 5.1.1", "status": "5.1.1"}] if email in self.bounced else [])
        if method == "POST" and path == "/v3/mail/send":
            if not isinstance(body, dict) or not body.get("personalizations") or not (body.get("from") or {}).get("email"):
                return Reply(400, {"errors": [{"message": "personalizations and from are required"}]})
            if not body.get("template_id") and not (body.get("subject") and body.get("content")):
                return Reply(400, {"errors": [{"message": "subject and content are required without a template"}]})
            with self.lock:
                self.sent.append(body)
                self.effects += 1
            return Reply(202, None, {"X-Message-Id": f"msg-{len(self.sent)}"}, raw=b"")
        return Reply(404, {"errors": [{"message": "not found"}]})
