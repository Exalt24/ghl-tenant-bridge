"""NeverBounce single check, written from https://developers.neverbounce.com/ (read 2026-12-13, see contracts/neverbounce/SOURCE.md).

Request: GET https://api.neverbounce.com/v4.2/single/check?key=<key>&email=<address>  (a `+` in the address must travel as %2B)
Answer:  {"status": "success", "result": valid|invalid|disposable|catchall|unknown, "flags": [...], "suggested_correction": "", "execution_time": n}
Errors arrive with a 200 and a `status` word: general_failure, auth_failure, temp_unavail, throttle_triggered, bad_referrer, plus a `message`.
The account credit call is not built: its answer shape is not on the pages that were read.
"""

from __future__ import annotations

from typing import Any

from ..http import ApiClient, Http, VendorError
from .base import Verdict, read_key

BASE_URL = "https://api.neverbounce.com/v4.2"

RESULT_TO_VERDICT = {
    "valid": "valid",
    "invalid": "invalid",
    "disposable": "invalid",
    "catchall": "risky",
    "unknown": "unknown",
}
STATUS_TO_ERROR = {
    "auth_failure": "auth",
    "throttle_triggered": "rate_limited",
    "temp_unavail": "server",
    "general_failure": "bad_request",
    "bad_referrer": "bad_request",
}
KEPT_FLAGS = ("role_account", "free_email_host", "disposable_email", "accepts_all", "spelling_mistake", "bad_syntax", "spamtrap_network")


def parse_single(body: Any, address: str) -> Verdict:
    if not isinstance(body, dict):
        raise VendorError("bad_response", "neverbounce", "the answer is not an object")
    status = body.get("status")
    if status != "success":
        kind = STATUS_TO_ERROR.get(status if isinstance(status, str) else "", "bad_response")
        raise VendorError(kind, "neverbounce", status if isinstance(status, str) and status in STATUS_TO_ERROR else "unknown status")
    result = body.get("result")
    if not isinstance(result, str):
        raise VendorError("bad_response", "neverbounce", "no result field")
    word = result.strip().lower()
    verdict = RESULT_TO_VERDICT.get(word)
    raw_flags = body.get("flags")
    flags = tuple(f for f in raw_flags if isinstance(f, str) and f in KEPT_FLAGS) if isinstance(raw_flags, list) else ()
    suggestion = body.get("suggested_correction")
    return Verdict(
        email=address,
        verdict=verdict or "unknown",
        vendor="neverbounce",
        vendor_result=word,
        flags=flags,
        suggestion=suggestion if isinstance(suggestion, str) and suggestion else None,
        mapped=verdict is not None,
    )


class NeverBounce(ApiClient):
    vendor = "neverbounce"

    def __init__(self, api_key: str, base_url: str = BASE_URL, *, timeout_s: int = 20, **kw: Any) -> None:
        super().__init__(base_url, **kw)
        self._key = api_key
        self.timeout_s = timeout_s

    def __repr__(self) -> str:
        return f"NeverBounce(base_url={self.base_url!r})"

    @classmethod
    def from_env(cls, key_env: str, base_url: str = BASE_URL, env: dict[str, str] | None = None, http: Http | None = None, **kw: Any) -> "NeverBounce":
        return cls(read_key(env, key_env, "neverbounce"), base_url, http=http, **kw)

    def verify(self, email: str) -> Verdict:
        # A throttle comes back as a 200 with status throttle_triggered, so the wait-and-retry sits here as well as on a 429.
        for attempt in range(self.max_tries):
            res = self.request("GET", "/single/check", params={"key": self._key, "email": email, "timeout": self.timeout_s})
            if res.status in (401, 403):
                raise VendorError("auth", self.vendor, f"http {res.status}")
            if res.status != 200:
                raise VendorError("bad_request", self.vendor, f"http {res.status}")
            try:
                body = res.json()
            except ValueError:
                raise VendorError("bad_response", self.vendor, "not JSON") from None
            try:
                return parse_single(body, email)
            except VendorError as exc:
                if exc.kind == "rate_limited" and attempt + 1 < self.max_tries:
                    self._wait(self._backoff(attempt), "rate_limited")
                    continue
                raise
        raise VendorError("rate_limited", self.vendor)

    def credits(self) -> int | None:
        return None
