"""Acquisity API client, written from https://developer.acquisity.ai and the OpenAPI file at https://api.acquisity.ai/openapi.json
(read 2026-12-19, see contracts/acquisity/SOURCE.md).

Calls, each from the page named in contracts/acquisity/SOURCE.md:
    GET  /me                                              who the key belongs to, its scopes and its workspace
    POST /workspaces/{ws}/campaigns                       a draft campaign (name only); 202 with an operation to poll
    POST /workspaces/{ws}/campaigns/{id}/sequence         email steps, `delayInDays` and `variants` of subject and body
    POST /workspaces/{ws}/campaigns/{id}/leads            1 to 1000 leads a call, an Idempotency-Key header is required
    GET  /workspaces/{ws}/campaigns/{id}/validate         what is still missing before a campaign could launch
    GET  /workspaces/{ws}/campaigns/{id}/metrics          sent, replies, bounces, meetings
    GET  /workspaces/{ws}/sending-accounts                the inboxes campaigns send from (an operation)
    POST /workspaces/{ws}/campaigns/{id}/pause            stop sending
    POST /workspaces/{ws}/webhooks                        an endpoint for reply events; the signing secret is shown once
There is no launch call on purpose: launching sends real email.
Authorization is `Authorization: Bearer <key>`. A slow write answers 202 with a Location header, and the operation behind it is polled until it ends.
"""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass, field
from typing import Any, Callable
from urllib.parse import urlsplit

from . import redact
from .http import ApiClient, Http, VendorError
from .instantly import _Window
from .sequence import Step
from .verify.base import read_key

BASE_URL = "https://api.acquisity.ai/v1"
MAX_BATCH = 1000
DEFAULT_BATCH = 500
CALLS_PER_WINDOW = 600  # "600 calls in 10 minutes for a token"
WINDOW_S = 600.0
POLL_START_S = 1.0
POLL_CAP_S = 30.0
MAX_POLLS = 12
LEAD_FIELDS = {"firstName", "lastName", "email", "company", "title", "phone", "linkedin", "website"}
LEAD_ALIASES = {
    "first_name": "firstName", "firstname": "firstName", "last_name": "lastName", "lastname": "lastName", "company_name": "company", "job_title": "title",
    "phone_number": "phone", "linkedin_profile": "linkedin",
}
WEBHOOK_EVENTS = ("inbox.reply.received",)
RUNNING = ("queued", "running")


@dataclass(frozen=True)
class Operation:
    id: str
    status: str
    result: dict[str, Any] | None = None
    error_code: str | None = None
    error_message: str | None = None


@dataclass
class BatchResult:
    index: int
    sent: int
    status: str = ""
    dispatch_status: str = ""
    idempotency_key: str = ""
    error: str | None = None


@dataclass(frozen=True)
class Readiness:
    ready: bool
    missing: tuple[str, ...]


@dataclass(frozen=True)
class Metrics:
    sent: int
    replies: int
    unique_replies: int
    bounced: int
    open_rate: float
    reply_rate: float
    bounce_rate: float
    meetings: int


@dataclass(frozen=True)
class WebhookEndpoint:
    id: str
    verification_status: str
    secret: str = field(default="", repr=False)


def _int(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _num(value: Any) -> float:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0.0


def idem_key(prefix: str, *parts: Any) -> str:
    digest = hashlib.sha256("\x1f".join(json.dumps(p, sort_keys=True, default=str) for p in parts).encode("utf-8")).hexdigest()[:24]
    return f"{prefix}-{digest}"


def to_acquisity_lead(row: dict[str, Any]) -> dict[str, Any]:
    lead: dict[str, Any] = {}
    custom: dict[str, Any] = {}
    for key, value in row.items():
        raw = key.strip()
        if value is None or value == "":
            continue
        name = LEAD_ALIASES.get(raw.lower().replace(" ", "_"), raw if raw in LEAD_FIELDS else raw.lower().replace(" ", "_"))
        if name in LEAD_FIELDS:
            lead[name] = value
        elif isinstance(value, (str, int, float, bool)):
            custom[name] = str(value)
    if custom:
        lead["customVariables"] = custom
    return lead


def sequence_body(steps: list[Step]) -> dict[str, Any]:
    if not steps:
        raise ValueError("the sequence has no steps")
    return {"steps": [{"delayInDays": s.delay_days, "variants": [{"subject": s.subject, "body": s.body}]} for s in steps]}


def parse_operation(body: Any) -> Operation:
    if not isinstance(body, dict) or not isinstance(body.get("id"), str) or not isinstance(body.get("status"), str):
        raise VendorError("bad_response", "acquisity", "an operation has no id or status")
    err = body.get("error") if isinstance(body.get("error"), dict) else {}
    result = body.get("result") if isinstance(body.get("result"), dict) else None
    return Operation(body["id"], body["status"], result, err.get("code") if isinstance(err.get("code"), str) else None, err.get("message") if isinstance(err.get("message"), str) else None)


def parse_metrics(body: Any) -> Metrics:
    data = body.get("data") if isinstance(body, dict) else None
    m = data.get("metrics") if isinstance(data, dict) else None
    if not isinstance(m, dict):
        raise VendorError("bad_response", "acquisity", "the metrics answer has no data.metrics")
    return Metrics(
        sent=_int(m.get("emailsSentCount")), replies=_int(m.get("replyCount")), unique_replies=_int(m.get("uniqueReplyCount")), bounced=_int(m.get("bouncedCount")),
        open_rate=_num(m.get("openRate")), reply_rate=_num(m.get("replyRate")), bounce_rate=_num(m.get("bounceRate")), meetings=_int(m.get("totalMeetingBooked")),
    )


class Acquisity(ApiClient):
    vendor = "acquisity"

    def __init__(
        self,
        api_key: str,
        workspace_id: str,
        base_url: str = BASE_URL,
        *,
        clock: Callable[[], float] = time.monotonic,
        calls_per_window: int = CALLS_PER_WINDOW,
        max_polls: int = MAX_POLLS,
        **kw: Any,
    ) -> None:
        super().__init__(base_url, **kw)
        if not workspace_id.strip() or "/" in workspace_id:
            raise ValueError("the workspace id is empty or not an id")
        self._key = api_key
        self.workspace_id = workspace_id.strip()
        self.max_polls = max_polls
        self._window = _Window(calls_per_window, WINDOW_S, clock, self.sleep)

    def __repr__(self) -> str:
        return f"Acquisity(base_url={self.base_url!r}, workspace={self.workspace_id!r})"

    @classmethod
    def from_env(cls, key_env: str, workspace_env: str, base_url: str = BASE_URL, env: dict[str, str] | None = None, http: Http | None = None, **kw: Any) -> "Acquisity":
        workspace = read_key(env, workspace_env, "acquisity workspace id")
        return cls(read_key(env, key_env, "acquisity"), workspace, base_url, http=http, **kw)

    def _ws(self, tail: str) -> str:
        return f"/workspaces/{self.workspace_id}{tail}"

    def _send(self, method: str, path: str, *, params: dict[str, Any] | None = None, json_body: Any = None, key: str | None = None) -> Any:
        """Returns (status, headers, body). An error status is raised here so no caller reads a failure as an answer."""
        headers = {"Authorization": f"Bearer {self._key}"}
        if key:
            headers["Idempotency-Key"] = key
        self._window.take()
        res = self.request(method, path, params=params, json_body=json_body, headers=headers)
        if res.status == 401:
            raise VendorError("auth", self.vendor, "http 401")
        if res.status == 403:
            raise VendorError("auth", self.vendor, "http 403, the key lacks a scope or the workspace")
        if res.status == 404:
            raise VendorError("bad_request", self.vendor, "not found")
        if res.status >= 400:
            code = ""
            try:
                err = res.json().get("error")
                code = err.get("code") if isinstance(err, dict) and isinstance(err.get("code"), str) else ""
            except (ValueError, AttributeError):
                pass
            raise VendorError("bad_request", self.vendor, f"http {res.status}" + (f" {code}" if code else ""))
        try:
            body = res.json() if res.body.strip() else None
        except ValueError:
            raise VendorError("bad_response", self.vendor, "not JSON") from None
        return res.status, res.headers, body

    def _operation(self, headers: dict[str, str], body: Any) -> Operation:
        """Follow a 202 to its end. The Location is read only for its id: this client never calls a host the Location names."""
        op = parse_operation(body)
        location = headers.get("location", "")
        op_id = urlsplit(location).path.rstrip("/").rsplit("/", 1)[-1] if location else op.id
        if op_id != op.id:
            raise VendorError("bad_response", self.vendor, "the Location and the body name different operations")
        wait = POLL_START_S
        for _ in range(self.max_polls):
            if op.status not in RUNNING:
                break
            self._wait(wait, "server")
            wait = min(wait * 2, POLL_CAP_S)
            _, _, polled = self._send("GET", f"/operations/{op.id}")
            op = parse_operation(polled)
        if op.status in RUNNING:
            raise VendorError("server", self.vendor, f"operation {op.id} still {op.status} after {self.max_polls} polls")
        return op

    def _write(self, method: str, path: str, body: Any, key: str) -> Operation | Any:
        status, headers, answer = self._send(method, path, json_body=body, key=key)
        if status == 202 or (isinstance(answer, dict) and "action" in answer and "status" in answer):  # a 200 replay of an earlier key is the operation itself
            return self._operation(headers, answer)
        return answer

    @staticmethod
    def _need_done(op: Operation, what: str) -> Operation:
        if op.status == "failed":
            raise VendorError("bad_request", "acquisity", f"{what} failed: {op.error_code or 'unknown'}")
        if op.status == "cancelled":
            raise VendorError("bad_request", "acquisity", f"{what} was cancelled")
        return op

    # ---- who am I -----------------------------------------------------------------------------------------------------------------
    def me(self) -> dict[str, Any]:
        _, _, body = self._send("GET", "/me")
        data = body.get("data") if isinstance(body, dict) else None
        if not isinstance(data, dict):
            raise VendorError("bad_response", self.vendor, "the /me answer has no data")
        return data

    # ---- campaign, sequence, leads --------------------------------------------------------------------------------------------------
    def create_campaign(self, name: str) -> str:
        if not name.strip():
            raise ValueError("a campaign needs a name")
        out = self._write("POST", self._ws("/campaigns"), {"name": name.strip()}, idem_key("outbound-campaign", self.workspace_id, name.strip()))
        if isinstance(out, Operation):
            self._need_done(out, "creating the campaign")
            res = out.result or {}
            campaign = res.get("campaign") if isinstance(res.get("campaign"), dict) else {}
            found = res.get("id") or res.get("campaignId") or campaign.get("id")
        else:
            data = out.get("data") if isinstance(out, dict) and isinstance(out.get("data"), dict) else out
            found = data.get("id") if isinstance(data, dict) else None
        if not isinstance(found, str) or not found:
            raise VendorError("bad_response", self.vendor, "the new campaign has no id")
        return found

    def set_sequence(self, campaign_id: str, steps: list[Step]) -> Operation | None:
        body = sequence_body(steps)
        out = self._write("POST", self._ws(f"/campaigns/{campaign_id}/sequence"), body, idem_key("outbound-seq", campaign_id, body))
        return self._need_done(out, "saving the sequence") if isinstance(out, Operation) else None

    def add_leads(self, campaign_id: str, rows: list[dict[str, Any]], *, batch_size: int = DEFAULT_BATCH, key_prefix: str = "outbound") -> list[BatchResult]:
        """One call per batch, each with an Idempotency-Key. A batch the vendor says may still finish (`timed_out`) is recorded and never resent."""
        if not 1 <= batch_size <= MAX_BATCH:
            raise ValueError(f"batch_size must be between 1 and {MAX_BATCH}")
        leads = [to_acquisity_lead(r) for r in rows]
        missing = [i for i, lead in enumerate(leads) if not lead.get("email")]
        if missing:
            raise ValueError(f"{len(missing)} lead(s) have no email, and a campaign needs one on every lead (first at row {missing[0] + 1})")
        results: list[BatchResult] = []
        for index, start in enumerate(range(0, len(leads), batch_size)):
            chunk = leads[start : start + batch_size]
            key = idem_key(f"{key_prefix}-{index}", campaign_id, [lead["email"] for lead in chunk])
            result = BatchResult(index=index, sent=len(chunk), idempotency_key=key)
            body = {"leads": chunk, "skipExistingInOtherCampaigns": True, "includePreviouslyContacted": False}
            try:
                out = self._write("POST", self._ws(f"/campaigns/{campaign_id}/leads"), body, key)
                if isinstance(out, Operation):
                    result.status = out.status
                    result.dispatch_status = str((out.result or {}).get("dispatchStatus") or "")
                    if out.status == "failed":
                        result.error = out.error_code or "failed"
                    elif out.status == "needs_attention":
                        result.error = result.dispatch_status or "needs_attention"
                else:
                    result.status = "succeeded"
            except VendorError as exc:
                if exc.kind == "auth":
                    raise
                result.error = exc.kind
            results.append(result)
        return results

    # ---- readiness, numbers, inboxes ------------------------------------------------------------------------------------------------
    def validate(self, campaign_id: str) -> Readiness:
        _, _, body = self._send("GET", self._ws(f"/campaigns/{campaign_id}/validate"))
        data = body.get("data") if isinstance(body, dict) else None
        if not isinstance(data, dict) or not isinstance(data.get("ready"), bool):
            raise VendorError("bad_response", self.vendor, "the validate answer has no data.ready")
        fails = data.get("failures") if isinstance(data.get("failures"), list) else []
        return Readiness(data["ready"], tuple(str(f.get("rule")) for f in fails if isinstance(f, dict) and f.get("rule")))

    def metrics(self, campaign_id: str) -> Metrics:
        _, _, body = self._send("GET", self._ws(f"/campaigns/{campaign_id}/metrics"))
        return parse_metrics(body)

    def sending_accounts(self) -> dict[str, Any]:
        status, headers, body = self._send("GET", self._ws("/sending-accounts"))
        if status == 202:
            op = self._need_done(self._operation(headers, body), "reading the sending accounts")
            body = op.result or {}
        elif isinstance(body, dict) and isinstance(body.get("data"), dict):
            body = body["data"]
        if not isinstance(body, dict):
            raise VendorError("bad_response", self.vendor, "the sending accounts answer is not an object")
        return body

    def pause(self, campaign_id: str) -> None:
        out = self._write("POST", self._ws(f"/campaigns/{campaign_id}/pause"), {}, idem_key("outbound-pause", campaign_id, time.strftime("%Y%m%d%H")))
        if isinstance(out, Operation):
            self._need_done(out, "pausing the campaign")

    # ---- webhooks --------------------------------------------------------------------------------------------------------------------
    def create_webhook(self, url: str, events: tuple[str, ...] = WEBHOOK_EVENTS) -> WebhookEndpoint:
        unknown = [e for e in events if not isinstance(e, str) or "." not in e]
        if unknown or not events:
            raise ValueError("give at least one event name such as inbox.reply.received")
        if not url.startswith("https://") and not url.startswith("http://127.0.0.1") and not url.startswith("http://localhost"):
            raise ValueError("the webhook URL must be https (or a local address for a test)")
        _, _, body = self._send("POST", self._ws("/webhooks"), json_body={"url": url, "events": list(events)}, key=idem_key("outbound-hook", self.workspace_id, url, list(events)))
        data = body.get("data") if isinstance(body, dict) else None
        if not isinstance(data, dict) or not isinstance(data.get("id"), str):
            raise VendorError("bad_response", self.vendor, "the new webhook endpoint has no id")
        secret = str(data.get("secret") or "")
        redact.register(secret)  # shown once by the vendor; from here no log line or error text may carry it
        return WebhookEndpoint(data["id"], str(data.get("verificationStatus") or ""), secret)


def total_sent(results: list[BatchResult]) -> int:
    return sum(r.sent for r in results if r.error is None)
