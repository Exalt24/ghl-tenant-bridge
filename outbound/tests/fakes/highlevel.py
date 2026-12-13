"""A stand-in for HighLevel's contact upsert and opportunity create, written from contracts/highlevel/SOURCE.md.

Rules: auth, version, location_required, tags_replace (an upsert that matches replaces the contact's whole tag list, as the page says),
opp_required, opp_duplicate, opp_name_length. Modes: "429", "500", "401".
"""

from __future__ import annotations

import itertools
from typing import Any

from ._base import FakeVendor, Reply

TOKEN = "ghl-test-token-0001"
LOCATION = "locTEST000000000001"
PIPELINE = "pipeTEST00000000001"
STAGE = "stageTEST0000000001"


class FakeHighLevel(FakeVendor):
    rules = {"auth", "version", "location_required", "tags_replace", "opp_required", "opp_duplicate", "opp_name_length"}

    def __init__(self) -> None:
        super().__init__()
        self.rules = set(type(self).rules)
        self.reset_state()

    def reset_state(self) -> None:
        self.contacts: dict[str, dict[str, Any]] = {}  # lower case email -> contact
        self.opportunities: dict[tuple[str, str], dict[str, Any]] = {}  # (contact id, pipeline id) -> opportunity
        self._ids = itertools.count(1)

    def respond(self, method: str, path: str, query: dict[str, list[str]], headers: dict[str, str], body: Any, mode: str) -> Reply:
        if "auth" in self.rules and (headers.get("authorization") != f"Bearer {TOKEN}" or mode == "401"):
            return Reply(401, {"statusCode": 401, "message": "Invalid token"})
        if "version" in self.rules and headers.get("version") != "v3":
            return Reply(401, {"statusCode": 401, "message": "version header was not found."})
        if mode == "429":
            return Reply(429, {"statusCode": 429, "message": "Too many requests"})
        if mode == "500":
            return Reply(500, {"statusCode": 500, "message": "boom"})
        if method == "POST" and path == "/contacts/upsert":
            return self.upsert(body)
        if method == "POST" and path == "/opportunities/":
            return self.create_opportunity(body)
        return Reply(404, {"statusCode": 404, "message": "no such route"})

    def upsert(self, body: Any) -> Reply:
        if not isinstance(body, dict) or ("location_required" in self.rules and not body.get("locationId")):
            return Reply(422, {"statusCode": 422, "message": ["locationId must be a string"]})
        email = str(body.get("email") or "").lower()
        existing = self.contacts.get(email)
        if existing is not None:
            if "tags_replace" in self.rules and "tags" in body:
                existing["tags"] = list(body["tags"])
            return Reply(201, {"new": False, "contact": {"id": existing["id"], "email": email, "locationId": body.get("locationId")}, "traceId": "t"})
        contact = {"id": f"contact{next(self._ids):04d}", "email": email, "tags": list(body.get("tags") or []), "source": body.get("source")}
        self.contacts[email] = contact
        with self.lock:
            self.effects += 1
        return Reply(201, {"new": True, "contact": {"id": contact["id"], "email": email, "locationId": body.get("locationId")}, "traceId": "t"})

    def create_opportunity(self, body: Any) -> Reply:
        if not isinstance(body, dict):
            return Reply(422, {"statusCode": 422, "message": "body must be an object"})
        if "opp_required" in self.rules:
            missing = [k for k in ("pipelineId", "locationId", "name", "status") if not body.get(k)]
            if missing or body.get("status") not in ("open", "won", "lost", "abandoned"):
                return Reply(422, {"statusCode": 422, "message": [f"{m} is required" for m in missing] or ["status must be one of open, won, lost, abandoned"]})
        if "opp_name_length" in self.rules and len(str(body.get("name"))) > 255:
            return Reply(422, {"statusCode": 422, "message": "name must be shorter than or equal to 255 characters"})
        key = (str(body.get("contactId")), str(body.get("pipelineId")))
        if "opp_duplicate" in self.rules and body.get("contactId") and key in self.opportunities:
            return Reply(400, {"code": "OPPORTUNITY_NO_DUPLICATE", "message": "duplicate", "meta": {"existingId": self.opportunities[key]["id"]}})
        opp = {"id": f"opp{next(self._ids):04d}", "name": body.get("name"), "status": body.get("status"), "contactId": body.get("contactId"), "pipelineId": body.get("pipelineId"), "pipelineStageId": body.get("pipelineStageId")}
        self.opportunities[key] = opp
        with self.lock:
            self.effects += 1
        return Reply(201, {"opportunity": opp})
