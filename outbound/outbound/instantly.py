"""Instantly API v2 client, written from https://developer.instantly.ai/ (read 2026-12-13, see contracts/instantly/SOURCE.md).

Calls, each from the page named in contracts/instantly/SOURCE.md:
    POST /api/v2/lead-lists            create a lead list                      (api-reference/leadlist/create-lead-list)
    POST /api/v2/leads/add             add up to 1000 leads to a campaign or a list, with an idempotency_key
    GET  /api/v2/campaigns/analytics   one row per campaign: sent, bounced, replies, opportunities
    GET  /api/v2/emails                the Unibox: replies, 20 requests a minute
    GET  /api/v2/lead-labels           the label names and their positive, negative or neutral meaning
Authorization is `Authorization: Bearer <key>`. The workspace limit is 100 requests a second and 6,000 a minute; over it is a 429.
"""

from __future__ import annotations

import hashlib
import re
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable

from .http import ApiClient, Http, VendorError
from .verify.base import read_key

BASE_URL = "https://api.instantly.ai/api/v2"
MAX_BATCH = 1000  # "Adds up to 1000 leads"
DEFAULT_BATCH = 500
MAX_KEY_CHARS = 128
EMAILS_PER_MINUTE = 20  # the List email page: "a rate limit of 20 requests per minute, unlike other API endpoints"
LEAD_FIELDS = ("email", "first_name", "last_name", "company_name", "job_title", "phone", "website", "personalization")
# `lt_interest_status` values as the page prints them.
INTEREST_STATUS = {1: "Interested", 2: "Meeting Booked", 3: "Meeting Completed", 4: "Won", 0: "Out of Office", -1: "Not Interested", -2: "Wrong Person", -3: "Lost", -4: "No Show"}
CAMPAIGN_STATUS = {0: "Draft", 1: "Active", 2: "Paused", 3: "Completed", 4: "Running Subsequences", -99: "Account Suspended", -1: "Accounts Unhealthy", -2: "Bounce Protect"}


@dataclass
class BatchResult:
    index: int
    sent: int
    uploaded: int = 0
    in_blocklist: int = 0
    duplicated: int = 0
    skipped: int = 0
    invalid_email: int = 0
    incomplete: int = 0
    duplicate_email: int = 0
    created_ids: tuple[str, ...] = ()
    idempotency_key: str = ""
    error: str | None = None


@dataclass(frozen=True)
class CampaignStats:
    campaign_id: str
    name: str
    status: int
    leads: int
    contacted: int
    sent: int
    replies: int
    replies_unique: int
    bounced: int
    unsubscribed: int
    opportunities: int
    opportunity_value: float = 0.0


@dataclass(frozen=True)
class Reply:
    id: str
    thread_id: str | None
    lead_email: str
    from_email: str
    campaign_id: str | None
    subject: str
    body_text: str
    is_auto_reply: bool
    i_status: int | None
    ai_interest_value: float | None
    timestamp_email: str


@dataclass(frozen=True)
class LeadLabel:
    id: str
    label: str
    interest_status_label: str
    interest_status: int | None


def _int(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _num(value: Any) -> float:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0.0


def parse_campaign_stats(row: Any) -> CampaignStats:
    if not isinstance(row, dict) or not isinstance(row.get("campaign_id"), str):
        raise VendorError("bad_response", "instantly", "an analytics row has no campaign_id")
    status = row.get("campaign_status")
    return CampaignStats(
        campaign_id=row["campaign_id"],
        name=str(row.get("campaign_name") or ""),
        status=status if isinstance(status, int) and not isinstance(status, bool) else 0,
        leads=_int(row.get("leads_count")),
        contacted=_int(row.get("contacted_count")),
        sent=_int(row.get("emails_sent_count")),
        replies=_int(row.get("reply_count")),
        replies_unique=_int(row.get("reply_count_unique")),
        bounced=_int(row.get("bounced_count")),
        unsubscribed=_int(row.get("unsubscribed_count")),
        opportunities=_int(row.get("total_opportunities")),
        opportunity_value=_num(row.get("total_opportunity_value")),
    )


_TAG = re.compile(r"<[^>]+>")


def parse_reply(row: Any) -> Reply:
    if not isinstance(row, dict) or not isinstance(row.get("id"), str):
        raise VendorError("bad_response", "instantly", "an email row has no id")
    body = row.get("body") if isinstance(row.get("body"), dict) else {}
    text = body.get("text") if isinstance(body.get("text"), str) else ""
    if not text and isinstance(body.get("html"), str):
        text = _TAG.sub(" ", body["html"].replace("<br/>", "\n").replace("<br>", "\n"))
    i_status = row.get("i_status")
    interest = row.get("ai_interest_value")
    lead = row.get("lead") if isinstance(row.get("lead"), str) else ""
    sender = row.get("from_address_email") if isinstance(row.get("from_address_email"), str) else ""
    return Reply(
        id=row["id"],
        thread_id=row.get("thread_id") if isinstance(row.get("thread_id"), str) else None,
        lead_email=(lead or sender).strip().lower(),
        from_email=sender.strip().lower(),
        campaign_id=row.get("campaign_id") if isinstance(row.get("campaign_id"), str) else None,
        subject=str(row.get("subject") or ""),
        body_text=text,
        is_auto_reply=row.get("is_auto_reply") == 1,
        i_status=i_status if isinstance(i_status, int) and not isinstance(i_status, bool) else None,
        ai_interest_value=float(interest) if isinstance(interest, (int, float)) and not isinstance(interest, bool) else None,
        timestamp_email=str(row.get("timestamp_email") or ""),
    )


class _Window:
    """At most `limit` calls in any `window_s` seconds: waits with the injected sleep, so a test runs without real time."""

    def __init__(self, limit: int, window_s: float, clock: Callable[[], float], sleep: Callable[[float], None]) -> None:
        self.limit, self.window_s, self.clock, self.sleep = limit, window_s, clock, sleep
        self.calls: deque[float] = deque()

    def take(self) -> float:
        waited = 0.0
        while True:
            now = self.clock()
            while self.calls and now - self.calls[0] >= self.window_s:
                self.calls.popleft()
            if len(self.calls) < self.limit:
                self.calls.append(now)
                return waited
            need = self.window_s - (now - self.calls[0])
            self.sleep(need)
            waited += need


def batch_key(prefix: str, index: int, leads: list[dict[str, Any]]) -> str:
    """One key per batch: the prefix, the position and a hash of the addresses in it, so resending the same file resends the same keys
    and the vendor inserts nothing twice. The vendor says a key is permanent, so a different batch must never share one."""
    digest = hashlib.sha256("\n".join(str(l.get("email") or "") for l in leads).encode("utf-8")).hexdigest()[:12]
    return f"{prefix}-{index}-{digest}"[:MAX_KEY_CHARS]


def to_instantly_lead(row: dict[str, Any]) -> dict[str, Any]:
    """A lead object allows only the documented fields (additionalProperties is false); any other column becomes a custom variable."""
    lead: dict[str, Any] = {}
    custom: dict[str, Any] = {}
    for key, value in row.items():
        name = key.strip().lower().replace(" ", "_")
        if value is None or value == "":
            continue
        if name in LEAD_FIELDS:
            lead[name] = value
        elif isinstance(value, (str, int, float, bool)):
            custom[name] = value
    if custom:
        lead["custom_variables"] = custom
    return lead


class Instantly(ApiClient):
    vendor = "instantly"

    def __init__(
        self,
        api_key: str,
        base_url: str = BASE_URL,
        *,
        clock: Callable[[], float] = time.monotonic,
        emails_per_minute: int = EMAILS_PER_MINUTE,
        **kw: Any,
    ) -> None:
        super().__init__(base_url, **kw)
        self._key = api_key
        self._emails_window = _Window(emails_per_minute, 60.0, clock, self.sleep)

    def __repr__(self) -> str:
        return f"Instantly(base_url={self.base_url!r})"

    @classmethod
    def from_env(cls, key_env: str, base_url: str = BASE_URL, env: dict[str, str] | None = None, http: Http | None = None, **kw: Any) -> "Instantly":
        return cls(read_key(env, key_env, "instantly"), base_url, http=http, **kw)

    def _call(self, method: str, path: str, *, params: dict[str, Any] | None = None, json_body: Any = None) -> Any:
        res = self.request(method, path, params=params, json_body=json_body, headers={"Authorization": f"Bearer {self._key}"})
        if res.status in (401, 403):
            raise VendorError("auth", self.vendor, f"http {res.status}")
        if res.status == 404:
            raise VendorError("bad_request", self.vendor, "not found")
        if res.status >= 400:
            raise VendorError("bad_request", self.vendor, f"http {res.status}")
        try:
            return res.json()
        except ValueError:
            raise VendorError("bad_response", self.vendor, "not JSON") from None

    # ---- leads -------------------------------------------------------------------------------------------------------------------
    def create_lead_list(self, name: str) -> dict[str, str]:
        body = self._call("POST", "/lead-lists", json_body={"name": name})
        if not isinstance(body, dict) or not isinstance(body.get("id"), str):
            raise VendorError("bad_response", self.vendor, "the new list has no id")
        return {"id": body["id"], "name": str(body.get("name") or name)}

    def add_leads(
        self,
        rows: list[dict[str, Any]],
        *,
        campaign_id: str | None = None,
        list_id: str | None = None,
        batch_size: int = DEFAULT_BATCH,
        key_prefix: str = "outbound",
        skip_if_in_workspace: bool = False,
        verify_leads_on_import: bool = False,
    ) -> list[BatchResult]:
        """Upload in batches and return one result per batch. A rejected batch is recorded and the next one still runs; a rejected key stops the run."""
        if bool(campaign_id) == bool(list_id):
            raise ValueError("give exactly one of campaign_id and list_id")
        if not 1 <= batch_size <= MAX_BATCH:
            raise ValueError(f"batch_size must be between 1 and {MAX_BATCH}")
        leads = [to_instantly_lead(r) for r in rows]
        if campaign_id:
            missing = [i for i, l in enumerate(leads) if not l.get("email")]
            if missing:
                raise ValueError(f"{len(missing)} lead(s) have no email, and a campaign needs one on every lead (first at row {missing[0] + 1})")
        results: list[BatchResult] = []
        for index, start in enumerate(range(0, len(leads), batch_size)):
            chunk = leads[start : start + batch_size]
            key = batch_key(key_prefix, index, chunk)
            body: dict[str, Any] = {"leads": chunk, "idempotency_key": key}
            body["campaign_id" if campaign_id else "list_id"] = campaign_id or list_id
            if skip_if_in_workspace:
                body["skip_if_in_workspace"] = True
            if verify_leads_on_import:
                body["verify_leads_on_import"] = True
            result = BatchResult(index=index, sent=len(chunk), idempotency_key=key)
            try:
                answer = self._call("POST", "/leads/add", json_body=body)
                self._read_batch(answer, result)
            except VendorError as exc:
                if exc.kind == "auth":
                    raise
                result.error = exc.kind
            results.append(result)
        return results

    @staticmethod
    def _read_batch(answer: Any, result: BatchResult) -> None:
        if not isinstance(answer, dict) or answer.get("status") != "success":
            raise VendorError("bad_response", "instantly", "the bulk add answer has no success status")
        result.uploaded = _int(answer.get("leads_uploaded"))
        result.in_blocklist = _int(answer.get("in_blocklist"))
        result.duplicated = _int(answer.get("duplicated_leads"))
        result.skipped = _int(answer.get("skipped_count"))
        result.invalid_email = _int(answer.get("invalid_email_count"))
        result.incomplete = _int(answer.get("incomplete_count"))
        result.duplicate_email = _int(answer.get("duplicate_email_count"))
        created = answer.get("created_leads")
        result.created_ids = tuple(c["id"] for c in created if isinstance(c, dict) and isinstance(c.get("id"), str)) if isinstance(created, list) else ()

    # ---- analytics and the Unibox ---------------------------------------------------------------------------------------------------
    def campaign_analytics(self, campaign_ids: list[str] | None = None, *, start_date: str | None = None, end_date: str | None = None) -> list[CampaignStats]:
        params: dict[str, Any] = {}
        if campaign_ids and len(campaign_ids) == 1:
            params["id"] = campaign_ids[0]
        elif campaign_ids:
            params["ids"] = list(campaign_ids)
        if start_date:
            params["start_date"] = start_date
        if end_date:
            params["end_date"] = end_date
        body = self._call("GET", "/campaigns/analytics", params=params)
        if not isinstance(body, list):
            raise VendorError("bad_response", self.vendor, "analytics is not a list")
        return [parse_campaign_stats(row) for row in body]

    def list_replies(self, *, campaign_id: str | None = None, since: str | None = None, page_size: int = 100, max_pages: int = 10) -> list[Reply]:
        """Received emails, newest first, following `next_starting_after`. Every page spends one of the 20 calls a minute."""
        if not 1 <= page_size <= 100:
            raise ValueError("page_size must be between 1 and 100")
        out: list[Reply] = []
        cursor: str | None = None
        for _ in range(max_pages):
            self._emails_window.take()
            params: dict[str, Any] = {"email_type": "received", "limit": page_size}
            if campaign_id:
                params["campaign_id"] = campaign_id
            if since:
                params["min_timestamp_created"] = since
            if cursor:
                params["starting_after"] = cursor
            body = self._call("GET", "/emails", params=params)
            if not isinstance(body, dict) or not isinstance(body.get("items"), list):
                raise VendorError("bad_response", self.vendor, "the emails page has no items list")
            out.extend(parse_reply(item) for item in body["items"])
            nxt = body.get("next_starting_after")
            if not isinstance(nxt, str) or not nxt or nxt == cursor or not body["items"]:
                break
            cursor = nxt
        return out

    def lead_labels(self) -> list[LeadLabel]:
        body = self._call("GET", "/lead-labels", params={"limit": 100})
        items = body.get("items") if isinstance(body, dict) else None
        if not isinstance(items, list):
            raise VendorError("bad_response", self.vendor, "the labels page has no items list")
        out = []
        for item in items:
            if isinstance(item, dict) and isinstance(item.get("id"), str) and isinstance(item.get("label"), str):
                status = item.get("interest_status")
                out.append(
                    LeadLabel(
                        id=item["id"],
                        label=item["label"],
                        interest_status_label=str(item.get("interest_status_label") or ""),
                        interest_status=status if isinstance(status, int) and not isinstance(status, bool) else None,
                    )
                )
        return out


def total_uploaded(results: list[BatchResult]) -> int:
    return sum(r.uploaded for r in results)
