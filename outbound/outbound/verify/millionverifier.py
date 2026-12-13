"""MillionVerifier single API, written from https://developer.millionverifier.com/ (read 2026-12-13, see contracts/millionverifier/SOURCE.md).

Request: GET https://api.millionverifier.com/api/v3/?api=<key>&email=<address>&timeout=<2..60>
Answer:  {"email", "quality", "result", "resultcode", "subresult", "free", "role", "didyoumean", "credits", "executiontime", "error", "livemode"}
Credits: GET /api/v3/credits?api=<key> -> {"credits", "bulk_credits", "renewing_credits", "plan"}
"""

from __future__ import annotations

from typing import Any

from ..http import ApiClient, Http, VendorError
from .base import Verdict, read_key

BASE_URL = "https://api.millionverifier.com"

# Result words are the bulk API's statuses and the single API's demo keys (ok, catch_all, invalid, unknown, disposable).
RESULT_TO_VERDICT = {
    "ok": "valid",
    "catch_all": "risky",
    "unknown": "unknown",
    "invalid": "invalid",
    "disposable": "invalid",
}


def classify_error(word: str) -> str:
    """The documented error example is `invalid_api_key`; the other demo keys name no_apikey, insufficient_credits and the like. The
    wording of those is ASSUMED, so the match is on the stem and anything else is a plain vendor error."""
    low = word.lower()
    if "key" in low:
        return "auth"
    if "credit" in low:
        return "credits"
    if "email" in low:
        return "bad_request"
    return "server"


def parse_single(body: Any, address: str) -> Verdict:
    if not isinstance(body, dict):
        raise VendorError("bad_response", "millionverifier", "the answer is not an object")
    error = body.get("error")
    if isinstance(error, str) and error:
        raise VendorError(classify_error(error), "millionverifier", error[:40] if error.replace("_", "").isalnum() else "")
    result = body.get("result")
    if not isinstance(result, str):
        raise VendorError("bad_response", "millionverifier", "no result field")
    word = result.strip().lower()
    verdict = RESULT_TO_VERDICT.get(word)
    flags = tuple(name for name in ("role", "free") if body.get(name) is True)
    sub = body.get("subresult")
    suggestion = body.get("didyoumean") or None
    return Verdict(
        email=address,
        verdict=verdict or "unknown",
        vendor="millionverifier",
        vendor_result=word,
        vendor_sub=sub if isinstance(sub, str) and sub else None,
        flags=flags,
        suggestion=suggestion if isinstance(suggestion, str) else None,
        mapped=verdict is not None,
    )


class MillionVerifier(ApiClient):
    vendor = "millionverifier"

    def __init__(self, api_key: str, base_url: str = BASE_URL, *, timeout_s: int = 20, **kw: Any) -> None:
        super().__init__(base_url, **kw)
        if not 2 <= timeout_s <= 60:
            raise ValueError("timeout_s must be between 2 and 60 (the documented range)")
        self._key = api_key
        self.timeout_s = timeout_s

    def __repr__(self) -> str:
        return f"MillionVerifier(base_url={self.base_url!r})"

    @classmethod
    def from_env(cls, key_env: str, base_url: str = BASE_URL, env: dict[str, str] | None = None, http: Http | None = None, **kw: Any) -> "MillionVerifier":
        return cls(read_key(env, key_env, "millionverifier"), base_url, http=http, **kw)

    def verify(self, email: str) -> Verdict:
        res = self.request("GET", "/api/v3/", params={"api": self._key, "email": email, "timeout": self.timeout_s})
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
        res = self.request("GET", "/api/v3/credits", params={"api": self._key})
        if res.status in (401, 403):
            raise VendorError("auth", self.vendor, f"http {res.status}")
        try:
            body = res.json()
        except ValueError:
            raise VendorError("bad_response", self.vendor, "not JSON") from None
        if isinstance(body, dict) and isinstance(body.get("error"), str) and body["error"]:
            raise VendorError(classify_error(body["error"]), self.vendor)
        value = body.get("credits") if isinstance(body, dict) else None
        if isinstance(value, bool) or not isinstance(value, int):
            raise VendorError("bad_response", self.vendor, "no credits field")
        return value
