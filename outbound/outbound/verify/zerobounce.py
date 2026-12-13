"""ZeroBounce single validator, written from https://www.zerobounce.net/docs/ (read 2026-12-13, see contracts/zerobounce/SOURCE.md).

Request: GET https://api.zerobounce.net/v2/validate?api_key=<key>&email=<address>&ip_address=
Answer:  {"address", "status", "sub_status", "free_email", "did_you_mean", "mx_found", ...}
         status is one of valid, invalid, catch-all, unknown, spamtrap, abuse, do_not_mail
Credits: GET /v2/getcredits?api_key=<key> -> {"Credits": n}, and {"Credits": -1} on an error
Limit:   80,000 requests in 10 seconds on /validate; going over blocks the key for 1 minute (the page does not name the HTTP code, 429 is ASSUMED)
"""

from __future__ import annotations

from typing import Any

from ..http import ApiClient, Http, VendorError
from .base import Verdict, read_key

BASE_URL = "https://api.zerobounce.net/v2"
BLOCK_SECONDS = 60.0  # "Exceeding this limit will result in a temporary block for 1 minute."

STATUS_TO_VERDICT = {
    "valid": "valid",
    "invalid": "invalid",
    "catch-all": "risky",
    "unknown": "unknown",
    "spamtrap": "invalid",
    "abuse": "invalid",
    "do_not_mail": "risky",
}
# The sub status moves a few results off their status default. Each row follows the page's "What to do" column: Safe to email -> valid,
# Review -> risky (and unknown for the unknown status), Avoid, Do not add and Delete from list -> invalid.
SUB_STATUS_OVERRIDE = {
    ("valid", "role_based_accept_all"): "risky",
    ("invalid", "mailbox_quota_exceeded"): "risky",
    ("do_not_mail", "disposable"): "invalid",
    ("do_not_mail", "mx_forward"): "invalid",
    ("do_not_mail", "global_suppression"): "invalid",
    ("do_not_mail", "toxic"): "invalid",
    ("do_not_mail", "role_based"): "invalid",
    ("do_not_mail", "role_based_catch_all"): "invalid",
    ("do_not_mail", "possible_trap"): "risky",
}


def verdict_for(status: str, sub_status: str) -> str | None:
    override = SUB_STATUS_OVERRIDE.get((status, sub_status))
    return override or STATUS_TO_VERDICT.get(status)


def parse_single(body: Any, address: str) -> Verdict:
    if not isinstance(body, dict):
        raise VendorError("bad_response", "zerobounce", "the answer is not an object")
    error = body.get("error")
    if isinstance(error, str) and error:
        low = error.lower()
        kind = "auth" if "key" in low else "credits" if "credit" in low else "bad_request"
        raise VendorError(kind, "zerobounce")
    status = body.get("status")
    if not isinstance(status, str):
        raise VendorError("bad_response", "zerobounce", "no status field")
    word = status.strip().lower()
    sub = body.get("sub_status")
    sub_word = sub.strip().lower() if isinstance(sub, str) and sub.strip() else None
    verdict = verdict_for(word, sub_word or "")
    suggestion = body.get("did_you_mean")
    flags = ("free_email",) if body.get("free_email") is True else ()
    if sub_word in ("role_based", "role_based_catch_all", "role_based_accept_all"):
        flags += ("role",)
    return Verdict(
        email=address,
        verdict=verdict or "unknown",
        vendor="zerobounce",
        vendor_result=word,
        vendor_sub=sub_word,
        flags=flags,
        suggestion=suggestion if isinstance(suggestion, str) and suggestion else None,
        mapped=verdict is not None,
    )


class ZeroBounce(ApiClient):
    vendor = "zerobounce"
    default_retry_after_s = BLOCK_SECONDS

    def __init__(self, api_key: str, base_url: str = BASE_URL, **kw: Any) -> None:
        super().__init__(base_url, **kw)
        self._key = api_key

    def __repr__(self) -> str:
        return f"ZeroBounce(base_url={self.base_url!r})"

    @classmethod
    def from_env(cls, key_env: str, base_url: str = BASE_URL, env: dict[str, str] | None = None, http: Http | None = None, **kw: Any) -> "ZeroBounce":
        return cls(read_key(env, key_env, "zerobounce"), base_url, http=http, **kw)

    def verify(self, email: str) -> Verdict:
        res = self.request("GET", "/validate", params={"api_key": self._key, "email": email, "ip_address": ""})
        if res.status in (401, 403):
            raise VendorError("auth", self.vendor, f"http {res.status}")
        if res.status != 200:
            raise VendorError("bad_request", self.vendor, f"http {res.status}")
        try:
            body = res.json()
        except ValueError:
            raise VendorError("bad_response", self.vendor, "not JSON") from None
        return parse_single(body, email)

    def credits(self) -> int | None:
        res = self.request("GET", "/getcredits", params={"api_key": self._key})
        if res.status in (401, 403):
            raise VendorError("auth", self.vendor, f"http {res.status}")
        try:
            body = res.json()
        except ValueError:
            raise VendorError("bad_response", self.vendor, "not JSON") from None
        value = body.get("Credits") if isinstance(body, dict) else None
        if isinstance(value, bool) or not isinstance(value, int):
            raise VendorError("bad_response", self.vendor, "no Credits field")
        if value < 0:
            raise VendorError("auth", self.vendor, "the vendor answered Credits -1, its documented error value")
        return value
