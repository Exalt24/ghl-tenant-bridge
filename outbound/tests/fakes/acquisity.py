"""A stand-in for the Acquisity API calls this package makes, written from contracts/acquisity/SOURCE.md.

Rules (named so a mutant can switch each off): bearer, workspace_scope, idempotency_required, batch_cap, sequence_one_of, lead_fields, sending_gate, webhook_https, replay.
Modes: "429", "429_retry_after", "500", "401", "timed_out" (an add-leads operation that ends needs_attention with dispatchStatus timed_out) (queued per request).
A slow write answers 202 with a Location and the operation needs `polls_needed` reads before it reports its end.
"""

from __future__ import annotations

import re
import uuid
from typing import Any

from ._base import FakeVendor, Reply

KEY = "acq_org_testkey0001"
WS = "ws-0001"
EMAIL_OK = re.compile(r"^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$")
LEAD_PROPS = {"firstName", "lastName", "email", "company", "title", "phone", "linkedin", "website", "customVariables"}


def envelope(status: int, code: str, message: str, headers: dict[str, str] | None = None) -> Reply:
    return Reply(status, {"error": {"code": code, "message": message, "requestId": str(uuid.uuid4())}}, headers)


class FakeAcquisity(FakeVendor):
    rules = {"bearer", "workspace_scope", "idempotency_required", "batch_cap", "sequence_one_of", "lead_fields", "sending_gate", "webhook_https", "replay"}

    def __init__(self) -> None:
        super().__init__()
        self.rules = set(type(self).rules)
        self.reset_state()

    def reset_state(self) -> None:
        self.operations: dict[str, dict[str, Any]] = {}
        self.campaigns: dict[str, dict[str, Any]] = {}
        self.keys: dict[tuple[str, str], str] = {}  # (path, idempotency key) -> operation id
        self.sending_ready = True
        self.polls_needed = 2
        self.metrics: dict[str, Any] = {}
        self.webhooks: list[dict[str, Any]] = []
        self.sending: dict[str, Any] = {"asOf": "2026-12-19T00:00:00Z", "summary": {"total": 1, "active": 1, "error": 0}, "accounts": [{"email": "alex@sending-domain.com"}], "warnings": []}

    # ---- operations ---------------------------------------------------------------------------------------------------------------
    def start_operation(self, action: str, final: dict[str, Any], key: tuple[str, str] | None = None) -> Reply:
        op_id = str(uuid.uuid4())
        self.operations[op_id] = {"id": op_id, "action": action, "final": final, "polls": 0}
        if key is not None:
            self.keys[key] = op_id
        return Reply(202, {"id": op_id, "status": "queued", "links": {"self": f"https://api.acquisity.ai/v1/operations/{op_id}"}}, {"Location": f"https://api.acquisity.ai/v1/operations/{op_id}"})

    def read_operation(self, op_id: str) -> Reply:
        op = self.operations.get(op_id)
        if op is None:
            return envelope(404, "not_found", "Operation not found.")
        op["polls"] += 1
        base = {"id": op_id, "action": op["action"], "result": None, "error": None, "createdAt": "2026-12-19T00:00:00Z", "links": {"self": f"/v1/operations/{op_id}"}}
        if op["polls"] <= self.polls_needed:
            return Reply(200, {**base, "status": "queued" if op["polls"] == 1 else "running"})
        return Reply(200, {**base, **op["final"]})

    def respond(self, method: str, path: str, query: dict[str, list[str]], headers: dict[str, str], body: Any, mode: str) -> Reply:
        if "bearer" in self.rules and (headers.get("authorization") != f"Bearer {KEY}" or mode == "401"):
            return envelope(401, "unauthorized", "Invalid or missing API key.")
        if mode == "429":
            return envelope(429, "rate_limited", "Too many requests.")
        if mode == "429_retry_after":
            return envelope(429, "rate_limited", "Too many requests.", {"Retry-After": "9"})
        if mode == "500":
            return envelope(500, "internal", "boom")
        if method == "GET" and path == "/v1/me":
            return Reply(200, {"data": {"credential": {"kind": "workspace_api_key", "readOnly": False}, "scopes": ["campaigns:read", "campaigns:write", "webhooks:write"], "workspace": {"id": WS, "name": "Test", "slug": "test"}}})
        m = re.fullmatch(r"/v1/operations/([\w-]+)", path)
        if method == "GET" and m:
            return self.read_operation(m.group(1))
        m = re.fullmatch(r"/v1/workspaces/([\w-]+)(/.*)", path)
        if not m:
            return envelope(404, "not_found", "No such route.")
        ws, tail = m.group(1), m.group(2)
        if "workspace_scope" in self.rules and ws != WS:
            return envelope(403, "forbidden", "This key cannot reach that workspace.")
        key = headers.get("idempotency-key")
        if method == "POST" and key and "replay" in self.rules and (path, key) in self.keys:
            op = self.operations[self.keys[(path, key)]]
            return Reply(200, {"id": op["id"], "action": op["action"], **op["final"], "result": op["final"].get("result"), "error": op["final"].get("error")})
        return self.route(method, tail, path, headers, body, mode, key)

    def route(self, method: str, tail: str, path: str, headers: dict[str, str], body: Any, mode: str, key: str | None) -> Reply:
        if method == "GET" and tail == "/sending-accounts":
            return self.start_operation("workspace.sending_accounts", {"status": "succeeded", "result": self.sending})
        if method == "POST" and tail == "/campaigns":
            return self.create(body, path, key)
        if method == "POST" and tail == "/webhooks":
            return self.add_webhook(body)
        m = re.fullmatch(r"/campaigns/([\w-]+)/(sequence|leads|validate|metrics|pause)", tail)
        if not m:
            return envelope(404, "not_found", "No such route.")
        cid, what = m.group(1), m.group(2)
        campaign = self.campaigns.get(cid)
        if campaign is None:
            return envelope(404, "not_found", "Campaign not found.")
        if method == "GET" and what == "validate":
            fails = []
            if not campaign["leads"]:
                fails.append({"rule": "leads_missing", "message": "Add at least one lead."})
            if not campaign["sequence"]:
                fails.append({"rule": "sequence_missing", "message": "Add at least one email step."})
            if not self.sending_ready:
                fails.append({"rule": "sending_accounts_missing", "message": "Connect a sending account."})
            return Reply(200, {"data": {"ready": not fails, "failures": fails}})
        if method == "GET" and what == "metrics":
            return Reply(200, self.metrics.get(cid) or {"data": {"metrics": {"emailsSentCount": 0, "replyCount": 0, "uniqueReplyCount": 0, "bouncedCount": 0}, "steps": []}})
        if method != "POST":
            return envelope(404, "not_found", "No such route.")
        if what == "sequence":
            return self.save_sequence(campaign, body, path, key)
        if what == "pause":
            campaign["status"] = "paused"
            return self.start_operation("campaign.pause", {"status": "succeeded", "result": {"status": "paused"}}, (path, key) if key else None)
        return self.add_leads(campaign, body, path, key, mode)

    def create(self, body: Any, path: str, key: str | None) -> Reply:
        if not isinstance(body, dict) or not isinstance(body.get("name"), str) or not body["name"].strip():
            return envelope(422, "validation_failed", "name is required")
        if "sending_gate" in self.rules and not self.sending_ready:
            return self.start_operation("campaign.create", {"status": "failed", "error": {"code": "failed_precondition", "message": "Sending isn't set up for this workspace.", "retryable": False}}, (path, key) if key else None)
        cid = str(uuid.uuid4())
        self.campaigns[cid] = {"id": cid, "name": body["name"], "status": "draft", "sequence": [], "leads": [], "emails": set()}
        with self.lock:
            self.effects += 1
        return self.start_operation("campaign.create", {"status": "succeeded", "result": {"id": cid, "status": "draft"}}, (path, key) if key else None)

    def save_sequence(self, campaign: dict[str, Any], body: Any, path: str, key: str | None) -> Reply:
        steps = body.get("steps") if isinstance(body, dict) else None
        niche = body.get("niche") if isinstance(body, dict) else None
        if "sequence_one_of" in self.rules and bool(steps) == bool(niche):
            return envelope(422, "validation_failed", "give exactly one of steps and niche")
        if steps:
            for step in steps:
                variants = step.get("variants") if isinstance(step, dict) else None
                if not isinstance(step.get("delayInDays"), int) or not isinstance(variants, list) or not variants or not all(v.get("subject") and v.get("body") for v in variants):
                    return envelope(422, "validation_failed", "each step needs delayInDays and variants with subject and body")
            campaign["sequence"] = steps
        return self.start_operation("campaign.sequence", {"status": "succeeded", "result": {"steps": len(steps or [])}}, (path, key) if key else None)

    def add_leads(self, campaign: dict[str, Any], body: Any, path: str, key: str | None, mode: str) -> Reply:
        if "idempotency_required" in self.rules and not key:
            return envelope(428, "idempotency_key_required", "Send an Idempotency-Key header.")
        leads = body.get("leads") if isinstance(body, dict) else None
        if not isinstance(leads, list) or not leads:
            return envelope(422, "validation_failed", "leads must be a list of 1 to 1000")
        if "batch_cap" in self.rules and len(leads) > 1000:
            return envelope(422, "validation_failed", "leads must have at most 1000 items")
        for lead in leads:
            if "lead_fields" in self.rules and (not isinstance(lead, dict) or set(lead) - LEAD_PROPS):
                return envelope(422, "validation_failed", "a lead has a field this API does not know")
            if not isinstance(lead, dict) or not EMAIL_OK.match(str(lead.get("email") or "")):
                return envelope(422, "validation_failed", "each lead needs a valid email")
        if mode == "timed_out":
            return self.start_operation("campaign.add_leads", {"status": "needs_attention", "result": {"dispatchStatus": "timed_out"}}, (path, key) if key else None)
        added = 0
        for lead in leads:
            low = lead["email"].lower()
            if low not in campaign["emails"]:
                campaign["emails"].add(low)
                campaign["leads"].append(low)
                added += 1
        with self.lock:
            self.effects += added
        return self.start_operation("campaign.add_leads", {"status": "succeeded", "result": {"dispatchStatus": "dispatched", "added": added}}, (path, key) if key else None)

    def add_webhook(self, body: Any) -> Reply:
        url = body.get("url") if isinstance(body, dict) else None
        events = body.get("events") if isinstance(body, dict) else None
        if not isinstance(url, str) or not isinstance(events, list) or not events:
            return envelope(422, "validation_failed", "url and events are required")
        if "webhook_https" in self.rules and not url.startswith("https://") and not url.startswith("http://127.0.0.1"):
            return envelope(422, "validation_failed", "the URL must be https")
        hook = {"id": f"wh-{len(self.webhooks) + 1}", "verificationStatus": "pending", "secret": "whsec-test-secret-value", "url": url, "events": events}
        self.webhooks.append(hook)
        return Reply(201, {"data": hook})
