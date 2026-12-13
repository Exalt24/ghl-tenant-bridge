"""A stand-in for the Instantly API v2 calls this package makes, written from contracts/instantly/SOURCE.md.

Rules (named so a mutant can switch each off): bearer, one_target, batch_cap, lead_fields, campaign_email, idempotency, emails_limit.
Modes: "429", "429_retry_after", "500", "400", "401" (queued per request).
"""

from __future__ import annotations

import re
import uuid
from typing import Any

from ._base import FakeVendor, Reply

KEY = "instantly-test-key-0001"
LEAD_PROPS = {"email", "personalization", "website", "last_name", "first_name", "company_name", "job_title", "phone", "lt_interest_status", "pl_value_lead", "assigned_to", "custom_variables"}
EMAIL_OK = re.compile(r"^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$")
EMAILS_PER_MINUTE = 20


class FakeInstantly(FakeVendor):
    rules = {"bearer", "one_target", "batch_cap", "lead_fields", "campaign_email", "idempotency", "emails_limit"}

    def __init__(self) -> None:
        super().__init__()
        self.rules = set(type(self).rules)
        self.reset_state()

    def reset_state(self) -> None:
        self.targets: dict[str, list[str]] = {}  # campaign or list id -> addresses stored
        self.keys: dict[tuple[str, str], list[dict[str, Any]]] = {}  # (target, idempotency key) -> created leads
        self.blocklist: set[str] = set()
        self.lists: dict[str, str] = {}
        self.analytics: list[dict[str, Any]] = []
        self.emails: list[dict[str, Any]] = []
        self.labels: list[dict[str, Any]] = []
        self.email_calls: list[float] = []
        self.clock = None

    def now(self) -> float:
        return self.clock.monotonic() if self.clock else 0.0

    def respond(self, method: str, path: str, query: dict[str, list[str]], headers: dict[str, str], body: Any, mode: str) -> Reply:
        if "bearer" in self.rules and (headers.get("authorization") != f"Bearer {KEY}" or mode == "401"):
            return Reply(401, {"statusCode": 401, "error": "Unauthorized", "message": "Invalid API key"})
        if mode == "429":
            return Reply(429, {"statusCode": 429, "error": "Too Many Requests", "message": "Rate limit exceeded"})
        if mode == "429_retry_after":
            return Reply(429, {"statusCode": 429, "error": "Too Many Requests", "message": "Rate limit exceeded"}, {"Retry-After": "7"})
        if mode == "500":
            return Reply(500, {"statusCode": 500, "error": "Internal Server Error", "message": "boom"})
        if mode == "400":
            return Reply(400, {"statusCode": 400, "error": "Bad Request", "message": "rejected"})
        if method == "POST" and path == "/api/v2/lead-lists":
            return self.create_list(body)
        if method == "POST" and path == "/api/v2/leads/add":
            return self.add_leads(body)
        if method == "GET" and path == "/api/v2/campaigns/analytics":
            return self.get_analytics(query)
        if method == "GET" and path == "/api/v2/emails":
            return self.get_emails(query)
        if method == "GET" and path == "/api/v2/lead-labels":
            return Reply(200, {"items": self.labels})
        return Reply(404, {"statusCode": 404, "error": "Not Found", "message": "no such route"})

    def create_list(self, body: Any) -> Reply:
        if not isinstance(body, dict) or not isinstance(body.get("name"), str) or not body["name"]:
            return Reply(400, {"statusCode": 400, "error": "Bad Request", "message": "body must have required property 'name'"})
        list_id = str(uuid.uuid4())
        self.lists[list_id] = body["name"]
        with self.lock:
            self.effects += 1
        return Reply(200, {"id": list_id, "organization_id": str(uuid.uuid4()), "name": body["name"], "has_enrichment_task": False, "timestamp_created": "2026-12-13T00:00:00.000Z"})

    def add_leads(self, body: Any) -> Reply:
        bad = lambda msg: Reply(400, {"statusCode": 400, "error": "Bad Request", "message": msg})  # noqa: E731
        if not isinstance(body, dict) or not isinstance(body.get("leads"), list) or not body["leads"]:
            return bad("body must have required property 'leads'")
        campaign, list_id = body.get("campaign_id"), body.get("list_id")
        if "one_target" in self.rules and bool(campaign) == bool(list_id):
            return bad("provide either campaign_id or list_id, not both")
        target = campaign or list_id
        leads = body["leads"]
        if "batch_cap" in self.rules and len(leads) > 1000:
            return bad("body/leads must NOT have more than 1000 items")
        for lead in leads:
            if "lead_fields" in self.rules and (not isinstance(lead, dict) or set(lead) - LEAD_PROPS):
                return bad("body/leads/0 must NOT have additional properties")
            if "campaign_email" in self.rules and campaign and not (isinstance(lead, dict) and lead.get("email")):
                return bad("each lead must contain an email when a campaign_id is given")
        key = body.get("idempotency_key")
        if "idempotency" in self.rules and key and (target, key) in self.keys:
            created = self.keys[(target, key)]
            return Reply(200, self._summary(len(leads), created, 0, 0, 0, 0))
        stored = self.targets.setdefault(target, [])
        created, invalid, blocked, dup_campaign, dup_payload = [], 0, 0, 0, 0
        seen: set[str] = set()
        for index, lead in enumerate(leads):
            email = (lead.get("email") or "").strip()
            if not EMAIL_OK.match(email):
                invalid += 1
                continue
            low = email.lower()
            if low in seen:
                dup_payload += 1
                continue
            seen.add(low)
            if low in self.blocklist:
                blocked += 1
                continue
            if low in stored:
                dup_campaign += 1
                continue
            stored.append(low)
            created.append({"id": str(uuid.uuid4()), "email": low, "index": index})
        if key:
            self.keys[(target, key)] = created
        with self.lock:
            self.effects += len(created)
        return Reply(200, self._summary(len(leads), created, invalid, blocked, dup_campaign, dup_payload))

    @staticmethod
    def _summary(total: int, created: list[dict[str, Any]], invalid: int, blocked: int, dup_campaign: int, dup_payload: int) -> dict[str, Any]:
        return {
            "status": "success", "total_sent": total, "leads_uploaded": len(created), "in_blocklist": blocked, "blocklist_used": None,
            "duplicated_leads": dup_campaign, "skipped_count": 0, "invalid_email_count": invalid, "incomplete_count": 0,
            "duplicate_email_count": dup_payload, "remaining_in_plan": 9000, "created_leads": created,
        }

    def get_analytics(self, query: dict[str, list[str]]) -> Reply:
        rows = self.analytics
        wanted = set(query.get("ids", [])) | set(query.get("id", []))
        if wanted:
            rows = [r for r in rows if r["campaign_id"] in wanted]
        return Reply(200, rows)

    def get_emails(self, query: dict[str, list[str]]) -> Reply:
        if "emails_limit" in self.rules:
            now = self.now()
            self.email_calls = [t for t in self.email_calls if now - t < 60.0]
            if len(self.email_calls) >= EMAILS_PER_MINUTE:
                return Reply(429, {"statusCode": 429, "error": "Too Many Requests", "message": "Rate limit exceeded"}, {"Retry-After": "60"})
            self.email_calls.append(now)
        items = [e for e in self.emails if (query.get("email_type") or ["received"])[0] == "received" and e.get("ue_type") == 2]
        if query.get("campaign_id"):
            items = [e for e in items if e.get("campaign_id") == query["campaign_id"][0]]
        limit = int((query.get("limit") or ["10"])[0])
        start = 0
        if query.get("starting_after"):
            ids = [e["id"] for e in items]
            start = ids.index(query["starting_after"][0]) + 1 if query["starting_after"][0] in ids else len(items)
        page = items[start : start + limit]
        out: dict[str, Any] = {"items": page}
        if start + limit < len(items) and page:
            out["next_starting_after"] = page[-1]["id"]
        return Reply(200, out)
