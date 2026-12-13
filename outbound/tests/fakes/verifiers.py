"""Stand-in servers for MillionVerifier, NeverBounce and ZeroBounce, hand written from the pages in contracts/<vendor>/SOURCE.md.

Each takes a `world`: address -> the vendor's own answer fields for that address. An address not in the world is a valid mailbox.
Modes (queued per request): "429", "500", "garbage" (not JSON), plus a vendor specific one named in each class.
"""

from __future__ import annotations

import time
from typing import Any

from ._base import FakeVendor, Reply

MV_KEY = "mv-test-key-0001"
NB_KEY = "nb-test-key-0001"
ZB_KEY = "zb-test-key-0001"


class _Common(FakeVendor):
    def reset_state(self) -> None:
        self.world: dict[str, dict[str, Any]] = {}
        self.credits = 12345

    def __init__(self) -> None:
        super().__init__()
        self.reset_state()

    def generic(self, mode: str) -> Reply | None:
        if mode == "429":
            return Reply(429, {"message": "slow down"})
        if mode == "429_retry_after":
            return Reply(429, {"message": "slow down"}, {"Retry-After": "3"})
        if mode == "500":
            return Reply(500, {"message": "oops"})
        if mode == "garbage":
            return Reply(200, raw=b"<html>not json</html>")
        return None


class FakeMillionVerifier(_Common):
    rules = {"key", "timeout_range", "email_required"}

    def __init__(self) -> None:
        super().__init__()
        self.rules = set(type(self).rules)

    def respond(self, method: str, path: str, query: dict[str, list[str]], headers: dict[str, str], body: Any, mode: str) -> Reply:
        hit = self.generic(mode)
        if hit:
            return hit
        key = (query.get("api") or [""])[0]
        if "key" in self.rules and key != MV_KEY:
            return Reply(200, {"error": "invalid_api_key"})
        if path == "/api/v3/credits":
            return Reply(200, {"credits": self.credits, "bulk_credits": self.credits, "renewing_credits": 0, "plan": 4})
        if path != "/api/v3/":
            return Reply(404, {"error": "not_found"})
        email = (query.get("email") or [""])[0]
        if "email_required" in self.rules and not email:
            return Reply(200, {"error": "no_email"})
        timeout = (query.get("timeout") or ["20"])[0]
        if "timeout_range" in self.rules and not (timeout.isdigit() and 2 <= int(timeout) <= 60):
            return Reply(200, {"error": "bad_timeout"})
        if mode == "insufficient_credits":
            return Reply(200, {"error": "insufficient_credits"})
        spec = self.world.get(email, {"result": "ok"})
        with self.lock:
            self.effects += 1
        return Reply(200, {"email": email, "quality": "good", "result": spec["result"], "resultcode": 1, "subresult": spec.get("subresult", "ok"), "free": spec.get("free", False), "role": spec.get("role", False), "didyoumean": spec.get("didyoumean", ""), "credits": self.credits, "executiontime": 1, "error": "", "livemode": True})


class FakeNeverBounce(_Common):
    rules = {"key", "email_required"}

    def __init__(self) -> None:
        super().__init__()
        self.rules = set(type(self).rules)

    def respond(self, method: str, path: str, query: dict[str, list[str]], headers: dict[str, str], body: Any, mode: str) -> Reply:
        hit = self.generic(mode)
        if hit:
            return hit
        if mode == "throttle":
            return Reply(200, {"status": "throttle_triggered", "message": "Too many requests", "execution_time": 3})
        if mode == "temp":
            return Reply(200, {"status": "temp_unavail", "message": "try later", "execution_time": 3})
        if path != "/v4.2/single/check":
            return Reply(404, {"status": "general_failure", "message": "no such path"})
        if "key" in self.rules and (query.get("key") or [""])[0] != NB_KEY:
            return Reply(200, {"status": "auth_failure", "message": "We were unable to authenticate your request.", "execution_time": 2})
        email = (query.get("email") or [""])[0]
        if "email_required" in self.rules and not email:
            return Reply(200, {"status": "general_failure", "message": "Missing required parameter 'email'", "execution_time": 2})
        spec = self.world.get(email, {"result": "valid"})
        with self.lock:
            self.effects += 1
        return Reply(200, {"status": "success", "result": spec["result"], "flags": spec.get("flags", ["has_dns", "has_dns_mx"]), "suggested_correction": spec.get("suggested_correction", ""), "execution_time": 40})


class FakeZeroBounce(_Common):
    rules = {"key", "email_required"}

    def __init__(self) -> None:
        super().__init__()
        self.rules = set(type(self).rules)

    def respond(self, method: str, path: str, query: dict[str, list[str]], headers: dict[str, str], body: Any, mode: str) -> Reply:
        hit = self.generic(mode)
        if hit:
            return hit
        key = (query.get("api_key") or [""])[0]
        if path == "/v2/getcredits":
            return Reply(200, {"Credits": self.credits if (key == ZB_KEY or "key" not in self.rules) else -1})
        if path != "/v2/validate":
            return Reply(404, {"error": "not found"})
        if "key" in self.rules and key != ZB_KEY:
            return Reply(200, {"error": "Invalid API key"})
        email = (query.get("email") or [""])[0]
        if "email_required" in self.rules and not email:
            return Reply(200, {"error": "email is required"})
        if mode == "no_credits":
            return Reply(200, {"error": "out of credits"})
        spec = self.world.get(email, {"status": "valid", "sub_status": ""})
        with self.lock:
            self.effects += 1
        local, _, domain = email.partition("@")
        return Reply(200, {"address": email, "status": spec["status"], "sub_status": spec.get("sub_status", ""), "account": local, "domain": domain, "did_you_mean": spec.get("did_you_mean", ""), "free_email": spec.get("free_email", False), "mx_found": "true", "processed_at": time.strftime("%Y-%m-%d %H:%M:%S")})
