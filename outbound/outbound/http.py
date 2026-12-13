"""A small HTTP layer on the standard library, and the retry loop every vendor client shares.

Rules, each with a test:
- A failure never carries the URL or a vendor body: a key travels in a query parameter for three of the vendors, so a URL is a secret.
- A 429 waits for `Retry-After` when there is one and for a capped doubling backoff when there is not. A wait longer than the
  cap ends the call with a `rate_limited` error instead of sleeping for minutes.
- A 5xx and a transport failure are retried a few times; every request this package sends is safe to repeat (a read, an upload with an
  idempotency key, an upsert, or a create that answers with the existing id).
- A host that is not this machine needs `OUTBOUND_LIVE=1` and https, so a stand-in URL left in a config cannot be mistaken for a live one and a
  live URL cannot be used by accident.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable

LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
MAX_BODY_BYTES = 8 * 1024 * 1024


class ConfigError(ValueError):
    """A readable reason that never contains a secret."""


class HttpFailure(Exception):
    """The request did not complete. `kind` is `timeout`, `connect` or `transport`; the URL is never in the message."""

    def __init__(self, kind: str) -> None:
        super().__init__(kind)
        self.kind = kind


class VendorError(Exception):
    """A vendor call ended in an error. `kind` is one of auth, credits, rate_limited, server, bad_request, bad_response, transport."""

    def __init__(self, kind: str, vendor: str, detail: str = "", retry_after: float | None = None) -> None:
        super().__init__(f"{vendor}: {kind}" + (f" ({detail})" if detail else ""))
        self.kind = kind
        self.vendor = vendor
        self.retry_after = retry_after


@dataclass
class Response:
    status: int
    headers: dict[str, str] = field(default_factory=dict)
    body: bytes = b""

    def json(self) -> Any:
        return json.loads(self.body.decode("utf-8"))

    @property
    def text(self) -> str:
        return self.body.decode("utf-8", errors="replace")


def check_base_url(url: str, live: bool, what: str) -> str:
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ConfigError(f"{what} is not an http or https address")
    if parsed.hostname in LOCAL_HOSTS:
        return url.rstrip("/")
    if not live:
        raise ConfigError(f"{what} points at a non-local host and OUTBOUND_LIVE is not 1")
    if parsed.scheme != "https":
        raise ConfigError(f"{what} must use https")
    return url.rstrip("/")


class Http:
    def __init__(self, timeout: float = 20.0) -> None:
        self.timeout = timeout

    def request(
        self, method: str, url: str, *, headers: dict[str, str] | None = None, params: dict[str, Any] | None = None, json_body: Any = None
    ) -> Response:
        if params:
            url = url + "?" + urllib.parse.urlencode(params, doseq=True, quote_via=urllib.parse.quote, safe="")
        data = None
        hdrs = {"Accept": "application/json", **(headers or {})}
        if json_body is not None:
            data = json.dumps(json_body).encode("utf-8")
            hdrs["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, method=method, headers=hdrs)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as res:  # noqa: S310 (scheme checked by check_base_url)
                return Response(res.status, {k.lower(): v for k, v in res.headers.items()}, res.read(MAX_BODY_BYTES))
        except urllib.error.HTTPError as err:
            body = err.read(MAX_BODY_BYTES)
            return Response(err.code, {k.lower(): v for k, v in err.headers.items()}, body)
        except TimeoutError:
            raise HttpFailure("timeout") from None
        except urllib.error.URLError as err:
            reason = err.reason
            raise HttpFailure("timeout" if isinstance(reason, TimeoutError) else "connect") from None
        except OSError:
            raise HttpFailure("transport") from None


def retry_after_seconds(headers: dict[str, str]) -> float | None:
    raw = headers.get("retry-after")
    if raw is None:
        return None
    try:
        value = float(raw.strip())
    except ValueError:
        return None
    return value if value >= 0 else None


class ApiClient:
    """Base of every vendor client: one base URL, the retry loop, and no secret in any message."""

    vendor = "vendor"
    default_retry_after_s: float | None = None

    def __init__(
        self,
        base_url: str,
        *,
        http: Http | None = None,
        sleep: Callable[[float], None] = time.sleep,
        max_tries: int = 4,
        max_wait_s: float = 60.0,
        live: bool = False,
        backoff_base_s: float = 1.0,
    ) -> None:
        self.base_url = check_base_url(base_url, live, f"{self.vendor} base url")
        self.http = http or Http()
        self.sleep = sleep
        self.max_tries = max_tries
        self.max_wait_s = max_wait_s
        self.backoff_base_s = backoff_base_s
        self.waited_s = 0.0

    def _backoff(self, attempt: int) -> float:
        return min(self.backoff_base_s * (2**attempt), self.max_wait_s)

    def _wait(self, seconds: float, kind: str) -> None:
        if seconds > self.max_wait_s:
            raise VendorError(kind, self.vendor, f"asked to wait {seconds:.0f}s, over the {self.max_wait_s:.0f}s cap")
        self.waited_s += seconds
        self.sleep(seconds)

    def request(
        self, method: str, path: str, *, params: dict[str, Any] | None = None, json_body: Any = None, headers: dict[str, str] | None = None, base: str | None = None
    ) -> Response:
        url = (base or self.base_url) + path
        last_kind = "server"
        for attempt in range(self.max_tries):
            try:
                res = self.http.request(method, url, headers=headers, params=params, json_body=json_body)
            except HttpFailure as exc:
                last_kind = "transport"
                if attempt + 1 < self.max_tries:
                    self._wait(self._backoff(attempt), "transport")
                    continue
                raise VendorError("transport", self.vendor, exc.kind) from None
            if res.status == 429:
                last_kind = "rate_limited"
                wait = retry_after_seconds(res.headers)
                if wait is None:
                    wait = self.default_retry_after_s if self.default_retry_after_s is not None else self._backoff(attempt)
                if attempt + 1 < self.max_tries:
                    self._wait(wait, "rate_limited")
                    continue
                raise VendorError("rate_limited", self.vendor, "still limited after the last try", retry_after=wait)
            if res.status >= 500:
                last_kind = "server"
                if attempt + 1 < self.max_tries:
                    self._wait(self._backoff(attempt), "server")
                    continue
                raise VendorError("server", self.vendor, f"http {res.status}")
            return res
        raise VendorError(last_kind, self.vendor)
