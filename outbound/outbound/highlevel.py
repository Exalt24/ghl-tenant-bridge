"""Route classified replies: an interested lead becomes a HighLevel contact plus an opportunity, an unsubscribe goes to the suppression list.

HighLevel calls, from the pages in contracts/highlevel/SOURCE.md (read 2026-12-13):
    POST https://services.leadconnectorhq.com/contacts/upsert   body locationId (required), email, source ...; answers 201 {"new": bool, "contact": {"id": ...}}
    POST https://services.leadconnectorhq.com/opportunities/   body pipelineId, locationId, name, status (required), pipelineStageId, contactId; answers 201 {"opportunity": {...}}
Headers: `Authorization: Bearer <token>` and `Version: v3`.

Two facts from those pages shape the code:
  - an upsert that finds a contact replaces ALL of its tags with the `tags` it was sent, so this client never sends `tags`;
  - a second opportunity for the same contact in the same pipeline is a 400 with code OPPORTUNITY_NO_DUPLICATE and the existing id in meta.existingId,
    which this client reads as "already there", so a retry after a crash never makes a second opportunity.

Idempotency is a primary key: `routed.reply_id`. A reply is claimed with one conditional INSERT; a row that is `done` is never routed again, and a row left
`pending` or `failed` (a crash or an outage in the middle) is resumed from the contact it already stored. Delivery is at least once with a stored outcome per
reply, never "exactly once". One process at a time: there is no cross process lock here.
"""

from __future__ import annotations

import logging
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .http import ApiClient, Http, VendorError
from .instantly import Reply
from .suppression import Suppression
from .triage import classify
from .verify.base import read_key

log = logging.getLogger("outbound.highlevel")

BASE_URL = "https://services.leadconnectorhq.com"
API_VERSION = "v3"
OPPORTUNITY_NAME_MAX = 255


class HighLevel(ApiClient):
    vendor = "highlevel"

    def __init__(self, token: str, location_id: str, pipeline_id: str, stage_id: str | None = None, base_url: str = BASE_URL, *, version: str = API_VERSION, **kw: Any) -> None:
        super().__init__(base_url, **kw)
        self._token = token
        self.location_id = location_id
        self.pipeline_id = pipeline_id
        self.stage_id = stage_id
        self.version = version

    def __repr__(self) -> str:
        return f"HighLevel(base_url={self.base_url!r})"

    @classmethod
    def from_env(
        cls, *, token_env: str, location_env: str, pipeline_env: str, stage_env: str | None = None, base_url: str = BASE_URL, env: dict[str, str] | None = None, http: Http | None = None, **kw: Any
    ) -> "HighLevel":
        stage = read_key(env, stage_env, "highlevel stage id") if stage_env else None
        return cls(
            read_key(env, token_env, "highlevel token"), read_key(env, location_env, "highlevel location id"), read_key(env, pipeline_env, "highlevel pipeline id"), stage, base_url, http=http, **kw
        )

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._token}", "Version": self.version}

    def upsert_contact(self, email: str, *, source: str = "instantly cold email") -> tuple[str, bool]:
        """(contact id, created). Sends no `tags`: an upsert that matches replaces the contact's whole tag list."""
        res = self.request("POST", "/contacts/upsert", json_body={"locationId": self.location_id, "email": email, "source": source}, headers=self._headers())
        if res.status in (401, 403):
            raise VendorError("auth", self.vendor, f"http {res.status}")
        if res.status not in (200, 201):
            raise VendorError("bad_request", self.vendor, f"http {res.status}")
        try:
            body = res.json()
            contact_id = body["contact"]["id"]
            created = bool(body.get("new"))
        except (ValueError, KeyError, TypeError):
            raise VendorError("bad_response", self.vendor, "the upsert answer has no contact id") from None
        if not isinstance(contact_id, str) or not contact_id:
            raise VendorError("bad_response", self.vendor, "the upsert answer has no contact id")
        return contact_id, created

    def create_opportunity(self, contact_id: str, name: str) -> tuple[str, bool]:
        """(opportunity id, created). A duplicate answer (400 OPPORTUNITY_NO_DUPLICATE) returns the existing id with created False."""
        body: dict[str, Any] = {
            "pipelineId": self.pipeline_id,
            "locationId": self.location_id,
            "name": name[:OPPORTUNITY_NAME_MAX],
            "status": "open",
            "contactId": contact_id,
        }
        if self.stage_id:
            body["pipelineStageId"] = self.stage_id
        res = self.request("POST", "/opportunities/", json_body=body, headers=self._headers())
        if res.status in (401, 403):
            raise VendorError("auth", self.vendor, f"http {res.status}")
        if res.status == 400:
            try:
                answer = res.json()
                if answer.get("code") == "OPPORTUNITY_NO_DUPLICATE":
                    existing = answer["meta"]["existingId"]
                    if isinstance(existing, str) and existing:
                        return existing, False
            except (ValueError, KeyError, TypeError, AttributeError):
                pass
            raise VendorError("bad_request", self.vendor, "http 400")
        if res.status not in (200, 201):
            raise VendorError("bad_request", self.vendor, f"http {res.status}")
        try:
            opportunity_id = res.json()["opportunity"]["id"]
        except (ValueError, KeyError, TypeError):
            raise VendorError("bad_response", self.vendor, "the opportunity answer has no id") from None
        if not isinstance(opportunity_id, str) or not opportunity_id:
            raise VendorError("bad_response", self.vendor, "the opportunity answer has no id")
        return opportunity_id, True


class Ledger:
    """What happened to each reply, one row per reply id. The primary key is the idempotency."""

    def __init__(self, path: str | Path = ":memory:") -> None:
        # check_same_thread is off because the webhook receiver opens the ledger in one thread and serves from another; it holds a lock around each delivery
        self.db = sqlite3.connect(str(path), isolation_level=None, check_same_thread=False)
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS routed (reply_id TEXT PRIMARY KEY, category TEXT NOT NULL, state TEXT NOT NULL, "
            "contact_id TEXT, opportunity_id TEXT, reason TEXT, updated_at REAL NOT NULL)"
        )

    def close(self) -> None:
        self.db.close()

    def claim(self, reply_id: str, category: str) -> sqlite3.Row | tuple | None:
        """None when this call made the row (it owns the work). Otherwise the row that is already there."""
        cur = self.db.execute("INSERT INTO routed (reply_id, category, state, updated_at) VALUES (?, ?, 'pending', ?) ON CONFLICT (reply_id) DO NOTHING", (reply_id, category, time.time()))
        if cur.rowcount == 1:
            return None
        return self.get(reply_id)

    def get(self, reply_id: str) -> tuple | None:
        return self.db.execute("SELECT reply_id, category, state, contact_id, opportunity_id, reason FROM routed WHERE reply_id = ?", (reply_id,)).fetchone()

    def update(self, reply_id: str, **fields: Any) -> None:
        allowed = {"state", "contact_id", "opportunity_id", "reason", "category"}
        if not fields or set(fields) - allowed:
            raise ValueError("update takes state, contact_id, opportunity_id, reason or category")
        sets = ", ".join(f"{k} = ?" for k in fields) + ", updated_at = ?"
        self.db.execute(f"UPDATE routed SET {sets} WHERE reply_id = ?", (*fields.values(), time.time(), reply_id))

    def counts(self) -> dict[str, int]:
        return {state: n for state, n in self.db.execute("SELECT state, COUNT(*) FROM routed GROUP BY state")}


@dataclass
class RouteSummary:
    seen: int = 0
    by_category: dict[str, int] = field(default_factory=dict)
    contacts_created: int = 0
    contacts_matched: int = 0
    opportunities_created: int = 0
    opportunities_existing: int = 0
    suppressed: int = 0
    already_done: int = 0
    failed: int = 0
    resumed: int = 0


def opportunity_name(reply: Reply) -> str:
    return f"Cold email reply: {reply.subject.strip() or reply.lead_email}"


def route_replies(replies: list[Reply], *, ledger: Ledger, suppression: Suppression, highlevel: HighLevel | None) -> RouteSummary:
    """Classify each reply and act on it once. `highlevel` may be None to run triage and suppression only."""
    summary = RouteSummary()
    for reply in replies:
        summary.seen += 1
        c = classify(subject=reply.subject, body=reply.body_text, sender=reply.from_email, is_auto_reply=reply.is_auto_reply, instantly_label=reply.i_status)
        summary.by_category[c.category] = summary.by_category.get(c.category, 0) + 1
        existing = ledger.claim(reply.id, c.category)
        if existing is not None:
            if existing[2] in ("done", "skipped"):
                summary.already_done += 1
                continue
            summary.resumed += 1
        if c.category == "unsubscribe":
            if suppression.add(reply.lead_email):
                summary.suppressed += 1
            ledger.update(reply.id, state="done", reason="suppressed")
            continue
        if c.category != "interested":
            ledger.update(reply.id, state="skipped", reason=c.category)
            continue
        if highlevel is None or not reply.lead_email:
            ledger.update(reply.id, state="skipped", reason="no highlevel configured" if highlevel is None else "no lead email")
            continue
        try:
            row = ledger.get(reply.id)
            contact_id = row[3] if row else None
            if not contact_id:
                contact_id, created = highlevel.upsert_contact(reply.lead_email)
                ledger.update(reply.id, contact_id=contact_id)
                summary.contacts_created += 1 if created else 0
                summary.contacts_matched += 0 if created else 1
            opportunity_id, created = highlevel.create_opportunity(contact_id, opportunity_name(reply))
            ledger.update(reply.id, opportunity_id=opportunity_id, state="done", reason="routed")
            summary.opportunities_created += 1 if created else 0
            summary.opportunities_existing += 0 if created else 1
        except VendorError as exc:
            if exc.kind == "auth":
                ledger.update(reply.id, state="failed", reason="auth")
                raise
            ledger.update(reply.id, state="failed", reason=exc.kind)
            summary.failed += 1
            log.warning("reply %s not routed: %s", reply.id, exc.kind)
    return summary
