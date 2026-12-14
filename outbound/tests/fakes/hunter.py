"""A stand-in for Hunter's Email Enrichment and Company Enrichment endpoints, written from contracts/hunter/SOURCE.md.

`people` maps an address to a person answer (the fields of the vendor's `data` object), `companies` maps a domain to a company answer, `claimed` is a set of
addresses whose owner asked Hunter to stop processing them. Anything else is a 404, as on the vendor page.
Rules (named so a mutant can switch each off): key, email_required, domain_required. Modes (queued per request): "429", "429_retry_after", "500", "garbage", "403".
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ._base import FakeVendor, Reply

KEY = "hunter-test-key-0001"
CONTRACTS = Path(__file__).resolve().parent.parent.parent / "contracts" / "hunter"
PERSON = json.loads((CONTRACTS / "person_find.doc.json").read_text(encoding="utf-8"))["data"]
COMPANY = json.loads((CONTRACTS / "company_find.doc.json").read_text(encoding="utf-8"))["data"]


class FakeHunter(FakeVendor):
    rules = {"key", "email_required", "domain_required"}

    def __init__(self) -> None:
        super().__init__()
        self.rules = set(type(self).rules)
        self.reset_state()

    def reset_state(self) -> None:
        self.people: dict[str, dict[str, Any]] = {}
        self.companies: dict[str, dict[str, Any]] = {}
        self.claimed: set[str] = set()

    def respond(self, method: str, path: str, query: dict[str, list[str]], headers: dict[str, str], body: Any, mode: str) -> Reply:
        if mode == "429":
            return Reply(429, {"errors": [{"details": "rate limit"}]})
        if mode == "429_retry_after":
            return Reply(429, {"errors": [{"details": "rate limit"}]}, {"Retry-After": "3"})
        if mode == "500":
            return Reply(500, {"errors": [{"details": "oops"}]})
        if mode == "garbage":
            return Reply(200, raw=b"<html>not json</html>")
        if mode == "403":
            return Reply(403, {"errors": [{"details": "forbidden"}]})
        if "key" in self.rules and headers.get("x-api-key") != KEY:
            return Reply(401, {"errors": [{"id": "authentication_failed"}]})
        if path == "/v2/people/find":
            email = (query.get("email") or [""])[0]
            if "email_required" in self.rules and not email:
                return Reply(400, {"errors": [{"details": "email is required"}]})
            with self.lock:
                self.effects += 1
            if email in self.claimed:
                return Reply(451, {"errors": [{"id": "claimed_email", "details": "claimed_email"}]})
            if email in self.people:
                return Reply(200, {"data": self.people[email], "meta": {"email": email}})
            return Reply(404, {"errors": [{"details": "no result"}]})
        if path == "/v2/companies/find":
            domain = (query.get("domain") or [""])[0]
            if "domain_required" in self.rules and not domain:
                return Reply(400, {"errors": [{"details": "domain is required"}]})
            with self.lock:
                self.effects += 1
            if domain in self.companies:
                return Reply(200, {"data": self.companies[domain]})
            return Reply(404, {"errors": [{"details": "no result"}]})
        return Reply(404, {"errors": [{"details": "no such path"}]})