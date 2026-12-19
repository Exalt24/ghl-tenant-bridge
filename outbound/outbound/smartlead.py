"""Smartlead API client, written from https://api.smartlead.ai/ (read 2026-12-19, see contracts/smartlead/SOURCE.md).

Calls, each from the page named in contracts/smartlead/SOURCE.md:
    GET  /users/get-by-api-key           check that a key works
    POST /campaigns/create               a campaign, created as a draft (name only)
    POST /campaigns/{id}/sequences       the email steps, with the wait in days
    GET  /email-accounts                 the connected inboxes, paged with offset and limit
    POST /campaigns/{id}/email-accounts  attach inboxes to a campaign
    POST /campaigns/{id}/leads           up to 1000 leads a call
    GET  /campaigns/{id}/analytics       counts of a campaign
    POST /campaigns/{id}/status          START, PAUSED or STOPPED (nothing here starts a campaign unless the caller asks)
    POST /campaigns/{id}/webhooks        reply, unsubscribe and bounce events to a URL
Authorization is `Authorization: Bearer <key>`. Every POST carries `X-Smartlead-Idempotency-Key`, so a resend after a timeout or a 409 (the first call is
still running) cannot make a second campaign or a second batch.
"""

from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass
from typing import Any, Callable

from .http import ApiClient, Http, VendorError
from .sequence import Step
from .verify.base import read_key

BASE_URL = "https://server.smartlead.ai/api/v1"
MAX_BATCH = 1000  # "lead_list ... max 1000, more is a 400"
DEFAULT_BATCH = 500
MAX_ACCOUNT_PAGE = 500
LEAD_FIELDS = ("email", "first_name", "last_name", "company_name", "website", "location", "linkedin_profile", "company_url")
LEAD_ALIASES = {"phone": "phone_number", "phone_number": "phone_number", "company": "company_name"}
MAX_CUSTOM_FIELDS = 200
STATUSES = ("START", "PAUSED", "STOPPED")
WEBHOOK_EVENTS = (
    "EMAIL_SENT", "FIRST_EMAIL_SENT", "EMAIL_OPEN", "EMAIL_LINK_CLICK", "EMAIL_REPLY", "LEAD_UNSUBSCRIBED", "LEAD_CATEGORY_UPDATED",
    "EMAIL_ACCOUNT_DISCONNECTED", "LINKEDIN_DISCONNECTED", "EMAIL_BOUNCE", "CAMPAIGN_STATUS_CHANGED", "UNTRACKED_REPLIES", "MANUAL_STEP_REACHED", "MANUAL_REPLY_SENT",
)
CONFLICT_TRIES = 3  # a 409 means the first call with this key is still running
CONFLICT_WAIT_S = 2.0


@dataclass(frozen=True)
class Campaign:
    id: int
    name: str


@dataclass(frozen=True)
class EmailAccount:
    id: int
    from_email: str
    from_name: str
    daily_limit: int
    sent_today: int
    smtp_ok: bool
    imap_ok: bool
    kind: str
    warmup_status: str
    campaigns: int


@dataclass
class BatchResult:
    index: int
    sent: int
    uploaded: int = 0
    duplicates: int = 0
    invalid: int = 0
    blocked: int = 0
    unsubscribed: int = 0
    bounced: int = 0
    in_other_campaign: int = 0
    lead_limit_exhausted: bool = False
    idempotency_key: str = ""
    error: str | None = None


@dataclass(frozen=True)
class CampaignStats:
    campaign_id: int
    name: str
    status: str
    leads: int
    sent: int
    opened: int
    clicked: int
    replied: int
    bounced: int
    unsubscribed: int
    interested: int


def _count(value: Any) -> int:
    """Counts come as strings ("1200") in the analytics answer and as numbers elsewhere."""
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return 0


def idem_key(prefix: str, *parts: Any) -> str:
    digest = hashlib.sha256("\x1f".join(str(p) for p in parts).encode("utf-8")).hexdigest()[:20]
    return f"{prefix}-{digest}"


def to_smartlead_lead(row: dict[str, Any]) -> dict[str, Any]:
    """A lead object allows only the documented fields (additionalProperties is false); every other column becomes a custom field."""
    lead: dict[str, Any] = {}
    custom: dict[str, Any] = {}
    for key, value in row.items():
        name = key.strip().lower().replace(" ", "_")
        if value is None or value == "":
            continue
        name = LEAD_ALIASES.get(name, name)
        if name in LEAD_FIELDS or name == "phone_number":
            lead[name] = value
        elif isinstance(value, (str, int, float, bool)):
            custom[name] = str(value)
    if len(custom) > MAX_CUSTOM_FIELDS:
        raise ValueError(f"a lead has {len(custom)} custom fields and the limit is {MAX_CUSTOM_FIELDS}")
    if custom:
        lead["custom_fields"] = custom
    return lead


def sequences_body(steps: list[Step]) -> dict[str, Any]:
    if not steps:
        raise ValueError("the sequence has no steps")
    return {
        "sequences": [
            {"seq_number": i, "seq_delay_details": {"delay_in_days": s.delay_days}, "subject": s.subject, "email_body": s.body, "seq_type": "EMAIL"}
            for i, s in enumerate(steps, 1)
        ]
    }


def parse_stats(body: Any) -> CampaignStats:
    if not isinstance(body, dict) or "id" not in body:
        raise VendorError("bad_response", "smartlead", "the analytics answer has no id")
    stats = body.get("campaign_lead_stats") if isinstance(body.get("campaign_lead_stats"), dict) else {}
    return CampaignStats(
        campaign_id=_count(body["id"]),
        name=str(body.get("name") or ""),
        status=str(body.get("status") or ""),
        leads=_count(body.get("total_count")),
        sent=_count(body.get("sent_count")),
        opened=_count(body.get("open_count")),
        clicked=_count(body.get("click_count")),
        replied=_count(body.get("reply_count")),
        bounced=_count(body.get("bounce_count")),
        unsubscribed=_count(body.get("unsubscribed_count")),
        interested=_count(stats.get("interested")),
    )


def parse_account(row: Any) -> EmailAccount:
    if not isinstance(row, dict) or not isinstance(row.get("id"), int) or not isinstance(row.get("from_email"), str):
        raise VendorError("bad_response", "smartlead", "an email account row has no id or address")
    warm = row.get("warmup_details") if isinstance(row.get("warmup_details"), dict) else {}
    return EmailAccount(
        id=row["id"],
        from_email=row["from_email"].strip().lower(),
        from_name=str(row.get("from_name") or ""),
        daily_limit=_count(row.get("message_per_day")),
        sent_today=_count(row.get("daily_sent_count")),
        smtp_ok=row.get("is_smtp_success") is True,
        imap_ok=row.get("is_imap_success") is True,
        kind=str(row.get("type") or ""),
        warmup_status=str(warm.get("status") or ""),
        campaigns=_count(row.get("campaign_count")),
    )


class Smartlead(ApiClient):
    vendor = "smartlead"

    def __init__(self, api_key: str, base_url: str = BASE_URL, *, conflict_wait_s: float = CONFLICT_WAIT_S, **kw: Any) -> None:
        super().__init__(base_url, **kw)
        self._key = api_key
        self.conflict_wait_s = conflict_wait_s

    def __repr__(self) -> str:
        return f"Smartlead(base_url={self.base_url!r})"

    @classmethod
    def from_env(cls, key_env: str, base_url: str = BASE_URL, env: dict[str, str] | None = None, http: Http | None = None, **kw: Any) -> "Smartlead":
        return cls(read_key(env, key_env, "smartlead"), base_url, http=http, **kw)

    def _call(self, method: str, path: str, *, params: dict[str, Any] | None = None, json_body: Any = None, key: str | None = None) -> Any:
        headers = {"Authorization": f"Bearer {self._key}"}
        if key:
            headers["X-Smartlead-Idempotency-Key"] = key
        for attempt in range(CONFLICT_TRIES):
            res = self.request(method, path, params=params, json_body=json_body, headers=headers)
            if res.status == 409 and key and attempt + 1 < CONFLICT_TRIES:
                self._wait(self.conflict_wait_s, "bad_request")
                continue
            break
        if res.status == 401:
            raise VendorError("auth", self.vendor, "http 401")
        if res.status == 402:
            raise VendorError("credits", self.vendor, "http 402")
        if res.status == 403:
            raise VendorError("auth", self.vendor, "http 403")
        if res.status == 404:
            raise VendorError("bad_request", self.vendor, "not found")
        if res.status == 409:
            raise VendorError("bad_request", self.vendor, "the first call with this key is still running")
        if res.status >= 400:
            raise VendorError("bad_request", self.vendor, f"http {res.status}")
        if not res.body.strip():
            raise VendorError("bad_request", self.vendor, "empty answer (an unknown id answers 200 with no body)")
        try:
            return res.json()
        except ValueError:
            raise VendorError("bad_response", self.vendor, "not JSON") from None

    @staticmethod
    def _ok(body: Any, what: str) -> dict[str, Any]:
        if not isinstance(body, dict) or body.get("ok") is False:
            raise VendorError("bad_response", "smartlead", f"{what} was not accepted")
        return body

    # ---- key, campaign, sequence ---------------------------------------------------------------------------------------------------
    def check_key(self) -> dict[str, Any]:
        body = self._call("GET", "/users/get-by-api-key")
        if not isinstance(body, dict):
            raise VendorError("bad_response", self.vendor, "the key check answered with something other than an object")
        return body

    def create_campaign(self, name: str) -> Campaign:
        if not name.strip():
            raise ValueError("a campaign needs a name")
        body = self._ok(self._call("POST", "/campaigns/create", json_body={"name": name.strip()}, key=idem_key("outbound-campaign", name.strip())), "the campaign")
        if not isinstance(body.get("id"), int) or isinstance(body.get("id"), bool):
            raise VendorError("bad_response", self.vendor, "the new campaign has no id")
        return Campaign(body["id"], str(body.get("name") or name))

    def set_sequence(self, campaign_id: int, steps: list[Step]) -> list[int]:
        body = sequences_body(steps)
        answer = self._ok(self._call("POST", f"/campaigns/{campaign_id}/sequences", json_body=body, key=idem_key("outbound-seq", campaign_id, body)), "the sequence")
        data = answer.get("data") if isinstance(answer.get("data"), dict) else {}
        rows = data.get("sequences")
        if not isinstance(rows, list) or len(rows) != len(steps):
            raise VendorError("bad_response", self.vendor, "the saved sequence does not have one row per step")
        return [r["id"] for r in rows if isinstance(r, dict) and isinstance(r.get("id"), int)]

    # ---- inboxes -----------------------------------------------------------------------------------------------------------------
    def list_email_accounts(self, *, page_size: int = 100, max_pages: int = 20) -> list[EmailAccount]:
        if not 1 <= page_size <= MAX_ACCOUNT_PAGE:
            raise ValueError(f"page_size must be between 1 and {MAX_ACCOUNT_PAGE}")
        out: list[EmailAccount] = []
        for page in range(max_pages):
            body = self._call("GET", "/email-accounts", params={"offset": page * page_size, "limit": page_size})
            if not isinstance(body, list):
                raise VendorError("bad_response", self.vendor, "the email accounts answer is not a list")
            out.extend(parse_account(row) for row in body)
            if len(body) < page_size:
                break
        return out

    def attach_email_accounts(self, campaign_id: int, account_ids: list[int]) -> int:
        if not account_ids:
            raise ValueError("give at least one email account id")
        ids = sorted(set(account_ids))
        body = self._ok(
            self._call("POST", f"/campaigns/{campaign_id}/email-accounts", json_body={"email_account_ids": ids}, key=idem_key("outbound-accounts", campaign_id, ids)),
            "the inbox list",
        )
        return _count(body.get("added_count")) + _count(body.get("already_associated_count"))

    # ---- leads -------------------------------------------------------------------------------------------------------------------
    def add_leads(self, campaign_id: int, rows: list[dict[str, Any]], *, batch_size: int = DEFAULT_BATCH, key_prefix: str = "outbound") -> list[BatchResult]:
        """Upload in batches and return one result per batch. A rejected batch is recorded and the next one still runs; a rejected key or an
        exhausted lead allowance stops the run."""
        if not 1 <= batch_size <= MAX_BATCH:
            raise ValueError(f"batch_size must be between 1 and {MAX_BATCH}")
        leads = [to_smartlead_lead(r) for r in rows]
        missing = [i for i, lead in enumerate(leads) if not lead.get("email")]
        if missing:
            raise ValueError(f"{len(missing)} lead(s) have no email, and a campaign needs one on every lead (first at row {missing[0] + 1})")
        results: list[BatchResult] = []
        for index, start in enumerate(range(0, len(leads), batch_size)):
            chunk = leads[start : start + batch_size]
            key = idem_key(f"{key_prefix}-{campaign_id}-{index}", [lead["email"] for lead in chunk])
            body = {"lead_list": chunk, "settings": {"ignore_global_block_list": False, "ignore_unsubscribe_list": False, "ignore_duplicate_leads_in_other_campaign": False}}
            result = BatchResult(index=index, sent=len(chunk), idempotency_key=key)
            try:
                self._read_batch(self._call("POST", f"/campaigns/{campaign_id}/leads", json_body=body, key=key), result)
            except VendorError as exc:
                if exc.kind in ("auth", "credits"):
                    raise
                result.error = exc.kind
            results.append(result)
            if result.lead_limit_exhausted:
                break
        return results

    @staticmethod
    def _read_batch(answer: Any, result: BatchResult) -> None:
        if not isinstance(answer, dict):
            raise VendorError("bad_response", "smartlead", "the lead upload answer is not an object")
        result.lead_limit_exhausted = answer.get("is_lead_limit_exhausted") is True
        if answer.get("ok") is not True and not result.lead_limit_exhausted:
            raise VendorError("bad_response", "smartlead", "the lead upload answer is not ok")
        if result.lead_limit_exhausted:
            result.error = "lead_limit_exhausted"
        result.uploaded = _count(answer.get("upload_count"))
        result.duplicates = _count(answer.get("duplicate_count")) or _count(answer.get("already_added_to_campaign"))
        result.invalid = _count(answer.get("invalid_email_count"))
        result.blocked = _count(answer.get("block_count"))
        unsub = answer.get("unsubscribed_leads")
        result.unsubscribed = len(unsub) if isinstance(unsub, list) else _count(unsub)
        result.bounced = _count(answer.get("bounce_count"))
        result.in_other_campaign = _count(answer.get("skipped_in_other_campaign_count"))

    # ---- stats, status, webhooks ---------------------------------------------------------------------------------------------------
    def campaign_stats(self, campaign_id: int) -> CampaignStats:
        return parse_stats(self._call("GET", f"/campaigns/{campaign_id}/analytics"))

    def set_status(self, campaign_id: int, status: str) -> None:
        if status not in STATUSES:
            raise ValueError(f"status must be one of {', '.join(STATUSES)}")
        self._ok(self._call("POST", f"/campaigns/{campaign_id}/status", json_body={"status": status}, key=idem_key("outbound-status", campaign_id, status, time.strftime("%Y%m%d%H"))), "the status")

    def create_webhook(self, campaign_id: int, name: str, url: str, events: tuple[str, ...] = ("EMAIL_REPLY", "LEAD_UNSUBSCRIBED")) -> int:
        unknown = [e for e in events if e not in WEBHOOK_EVENTS]
        if unknown or not events:
            raise ValueError(f"unknown or missing webhook event(s): {', '.join(unknown) or 'none given'}")
        if not url.startswith("https://") and not url.startswith("http://127.0.0.1") and not url.startswith("http://localhost"):
            raise ValueError("the webhook URL must be https (or a local address for a test)")
        body = self._ok(
            self._call("POST", f"/campaigns/{campaign_id}/webhooks", json_body={"name": name, "webhook_url": url, "event_types": list(events)}, key=idem_key("outbound-hook", campaign_id, url, events)),
            "the webhook",
        )
        if not isinstance(body.get("id"), int):
            raise VendorError("bad_response", self.vendor, "the new webhook has no id")
        return body["id"]


def total_uploaded(results: list[BatchResult]) -> int:
    return sum(r.uploaded for r in results)
