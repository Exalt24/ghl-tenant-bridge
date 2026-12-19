"""A stand-in for the Smartlead API calls this package makes, written from contracts/smartlead/SOURCE.md.

Rules (named so a mutant can switch each off): auth, batch_cap, lead_fields, email_required, idempotency, delay_days, status_needs_sequence, webhook_events, account_page.
Modes: "429", "429_retry_after", "500", "400", "401", "409_running" (queued per request).
"""

from __future__ import annotations

import re
from typing import Any

from ._base import FakeVendor, Reply

KEY = "smartlead-test-key-0001"
LEAD_PROPS = {"email", "first_name", "last_name", "company_name", "phone_number", "website", "location", "linkedin_profile", "company_url", "custom_fields"}
EMAIL_OK = re.compile(r"^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$")
EVENTS = {
    "EMAIL_SENT", "FIRST_EMAIL_SENT", "EMAIL_OPEN", "EMAIL_LINK_CLICK", "EMAIL_REPLY", "LEAD_UNSUBSCRIBED", "LEAD_CATEGORY_UPDATED", "EMAIL_ACCOUNT_DISCONNECTED",
    "LINKEDIN_DISCONNECTED", "EMAIL_BOUNCE", "CAMPAIGN_STATUS_CHANGED", "UNTRACKED_REPLIES", "MANUAL_STEP_REACHED", "MANUAL_REPLY_SENT",
}
STATUSES = {"START", "PAUSED", "STOPPED", "ARCHIVED"}


def err(status: int, message: str) -> Reply:
    return Reply(status, {"error": message})


class FakeSmartlead(FakeVendor):
    rules = {"auth", "batch_cap", "lead_fields", "email_required", "idempotency", "delay_days", "status_needs_sequence", "webhook_events", "account_page"}

    def __init__(self) -> None:
        super().__init__()
        self.rules = set(type(self).rules)
        self.reset_state()

    def reset_state(self) -> None:
        self.next_id = 1000
        self.campaigns: dict[int, dict[str, Any]] = {}
        self.keys: dict[tuple[str, str], Reply] = {}  # (path, idempotency key) -> the first answer
        self.accounts: list[dict[str, Any]] = []
        self.blocklist: set[str] = set()
        self.unsubscribed: set[str] = set()
        self.lead_allowance = 100000
        self.webhooks: list[dict[str, Any]] = []
        self.analytics: dict[int, dict[str, Any]] = {}

    def respond(self, method: str, path: str, query: dict[str, list[str]], headers: dict[str, str], body: Any, mode: str) -> Reply:
        if "auth" in self.rules and (headers.get("authorization") != f"Bearer {KEY}" or mode == "401"):
            return Reply(401, {"message": "Invalid API Key"})
        if mode == "429":
            return Reply(429, {"error": {"code": "RATE_LIMITED", "message": "slow down", "scope": "account", "retry_after_seconds": 3}})
        if mode == "429_retry_after":
            return Reply(429, {"error": {"code": "RATE_LIMITED", "message": "slow down", "scope": "account", "retry_after_seconds": 7}}, {"Retry-After": "7"})
        if mode == "500":
            return Reply(500, {"error": "boom"})
        if mode == "400":
            return Reply(400, {"statusCode": 400, "error": "Bad Request", "message": "rejected"})
        if mode == "409_running":
            return Reply(409, {"error": "a request with this idempotency key is still running"})
        key = headers.get("x-smartlead-idempotency-key")
        if method == "POST" and key and "idempotency" in self.rules and (path, key) in self.keys:
            first = self.keys[(path, key)]
            return Reply(first.status, headers={**first.headers, "X-Smartlead-Idempotent-Replayed": "true"}, raw=first.raw)
        reply = self.route(method, path, query, body)
        if method == "POST" and key and reply.status < 300:
            self.keys[(path, key)] = reply
        return reply

    def route(self, method: str, path: str, query: dict[str, list[str]], body: Any) -> Reply:
        if method == "GET" and path == "/api/v1/users/get-by-api-key":
            return Reply(200, {"id": 1, "email": "owner@example.com", "plan": "trial"})
        if method == "POST" and path == "/api/v1/campaigns/create":
            return self.create(body)
        if method == "GET" and path == "/api/v1/email-accounts":
            return self.list_accounts(query)
        m = re.fullmatch(r"/api/v1/campaigns/(\d+)/(sequences|email-accounts|leads|status|webhooks|analytics)", path)
        if not m:
            return Reply(404, {"error": {"code": "NOT_FOUND", "message": "no such route"}})
        cid, what = int(m.group(1)), m.group(2)
        campaign = self.campaigns.get(cid)
        if campaign is None:
            return Reply(200, raw=b"")  # "some reads return 200 with an empty body for an unknown id"
        if method == "GET" and what == "analytics":
            return Reply(200, self.analytics.get(cid) or {"id": cid, "name": campaign["name"], "status": campaign["status"], "sent_count": "0", "total_count": str(len(campaign["leads"]))})
        if method != "POST":
            return Reply(404, {"error": {"code": "NOT_FOUND", "message": "no such route"}})
        return {"sequences": self.save_sequences, "email-accounts": self.attach, "leads": self.add_leads, "status": self.set_status, "webhooks": self.add_webhook}[what](campaign, body)

    def create(self, body: Any) -> Reply:
        if not isinstance(body, dict) or not isinstance(body.get("name"), str) or not body["name"].strip() or set(body) - {"name", "client_id"}:
            return Reply(400, {"statusCode": 400, "error": "Bad Request", "message": "name is required", "validation": {"source": "body", "keys": ["name"]}})
        self.next_id += 1
        self.campaigns[self.next_id] = {"id": self.next_id, "name": body["name"], "status": "DRAFTED", "sequences": [], "accounts": set(), "leads": [], "emails": set()}
        with self.lock:
            self.effects += 1
        return Reply(200, {"ok": True, "id": self.next_id, "name": body["name"], "created_at": "2026-12-19T00:00:00.000Z"})

    def list_accounts(self, query: dict[str, list[str]]) -> Reply:
        offset = int((query.get("offset") or ["0"])[0])
        limit = int((query.get("limit") or ["100"])[0])
        if "account_page" in self.rules and not 1 <= limit <= 500:
            return Reply(400, {"statusCode": 400, "error": "Bad Request", "message": "limit must be between 1 and 500"})
        return Reply(200, self.accounts[offset : offset + limit])

    def save_sequences(self, campaign: dict[str, Any], body: Any) -> Reply:
        rows = body.get("sequences") if isinstance(body, dict) else None
        if not isinstance(rows, list) or not rows:
            return Reply(400, {"statusCode": 400, "error": "Bad Request", "message": "sequences is required"})
        saved = []
        for i, row in enumerate(rows, 1):
            if not isinstance(row, dict) or row.get("seq_number") != i:
                return Reply(400, {"statusCode": 400, "error": "Bad Request", "message": "seq_number must count from 1"})
            delay = row.get("seq_delay_details")
            if "delay_days" in self.rules and not (isinstance(delay, dict) and isinstance(delay.get("delay_in_days"), int) and "delay_in_hours" not in delay):
                return Reply(400, {"statusCode": 400, "error": "Bad Request", "message": "seq_delay_details.delay_in_days is required"})
            if not row.get("email_body") or not row.get("subject"):
                return Reply(400, {"statusCode": 400, "error": "Bad Request", "message": "subject and email_body are required"})
            saved.append({"seqNumber": i, "id": 9000 + campaign["id"] * 10 + i})
        campaign["sequences"] = rows
        return Reply(200, {"ok": True, "data": {"sequences": saved}})

    def attach(self, campaign: dict[str, Any], body: Any) -> Reply:
        ids = body.get("email_account_ids") if isinstance(body, dict) else None
        if not isinstance(ids, list) or not ids or not all(isinstance(i, int) for i in ids):
            return Reply(400, {"statusCode": 400, "error": "Bad Request", "message": "email_account_ids must be a list of numbers"})
        known = {a["id"] for a in self.accounts}
        if set(ids) - known:
            return Reply(400, {"error": "unknown email account"})
        already = len(set(ids) & campaign["accounts"])
        campaign["accounts"] |= set(ids)
        return Reply(200, {"ok": True, "result": "ok", "added_count": len(set(ids)) - already, "already_associated_count": already})

    def add_leads(self, campaign: dict[str, Any], body: Any) -> Reply:
        bad = lambda msg: Reply(400, {"statusCode": 400, "error": "Bad Request", "message": msg})  # noqa: E731
        leads = body.get("lead_list") if isinstance(body, dict) else None
        if not isinstance(leads, list) or not leads:
            return bad("lead_list is required")
        if "batch_cap" in self.rules and len(leads) > 1000:
            return bad("lead_list must not have more than 1000 items")
        for lead in leads:
            if "lead_fields" in self.rules and (not isinstance(lead, dict) or set(lead) - LEAD_PROPS):
                return bad("lead_list/0 must NOT have additional properties")
            if "email_required" in self.rules and not (isinstance(lead, dict) and lead.get("email")):
                return bad("each lead needs an email")
        uploaded = invalid = blocked = dup = unsub = 0
        invalid_list = []
        exhausted = False
        seen: set[str] = set()
        for lead in leads:
            email = (lead.get("email") or "").strip()
            low = email.lower()
            if not EMAIL_OK.match(email):
                invalid += 1
                invalid_list.append(email)
            elif low in campaign["emails"] or low in seen:
                dup += 1
            elif low in self.blocklist:
                blocked += 1
            elif low in self.unsubscribed:
                unsub += 1
            elif self.lead_allowance <= 0:
                exhausted = True
            else:
                seen.add(low)
                campaign["emails"].add(low)
                campaign["leads"].append(low)
                self.lead_allowance -= 1
                uploaded += 1
        with self.lock:
            self.effects += uploaded
        return Reply(200, {
            "ok": not exhausted, "upload_count": uploaded, "total_leads": len(leads), "already_added_to_campaign": dup, "duplicate_count": dup, "invalid_email_count": invalid,
            "invalid_emails": invalid_list, "block_count": blocked, "unsubscribed_leads": [], "bounce_count": 0, "skipped_in_other_campaign_count": 0,
            "is_lead_limit_exhausted": exhausted, "lead_import_stopped_count": 0,
        } | ({"unsubscribed_leads": ["x"] * unsub} if unsub else {}))

    def set_status(self, campaign: dict[str, Any], body: Any) -> Reply:
        status = body.get("status") if isinstance(body, dict) else None
        if status not in STATUSES:
            return Reply(400, {"statusCode": 400, "error": "Bad Request", "message": "status is not one of START, PAUSED, STOPPED, ARCHIVED"})
        if "status_needs_sequence" in self.rules and status == "START" and not campaign["sequences"]:
            return Reply(400, {"error": "a campaign needs a sequence and a schedule before it starts"})
        campaign["status"] = status
        return Reply(200, {"ok": True})

    def add_webhook(self, campaign: dict[str, Any], body: Any) -> Reply:
        if not isinstance(body, dict) or not isinstance(body.get("webhook_url"), str) or not body["webhook_url"].startswith(("http://", "https://")):
            return Reply(400, {"statusCode": 400, "error": "Bad Request", "message": "webhook_url must be http or https"})
        events = body.get("event_types")
        if not isinstance(events, list) or not events or ("webhook_events" in self.rules and set(events) - EVENTS):
            return Reply(400, {"statusCode": 400, "error": "Bad Request", "message": "event_types has an unknown event"})
        hook = {"id": 500 + len(self.webhooks), "name": body.get("name"), "webhook_url": body["webhook_url"], "event_types": events}
        self.webhooks.append(hook)
        return Reply(200, {"ok": True, **hook})
