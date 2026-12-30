"""The lead desk: import a CSV, keep duplicates out, search by phone, convert a prospect to a lead and work it.

Connections are psycopg 3 with autocommit on; every operation is its own transaction. The database holds the
rules (unique identities, stage list, one open callback per lead, append only notes and events); this module
adds the readable errors and the stage graph.
"""
from __future__ import annotations

import csv
import io
import json
import pathlib
import re
from datetime import datetime

import psycopg
from psycopg import errors

from .normalise import normalise_email, normalise_phone

STAGES = ("new", "contacted", "qualified", "proposal", "won", "lost")
NEXT_STAGES = {
    "new": {"contacted"},
    "contacted": {"qualified", "lost"},
    "qualified": {"proposal", "lost"},
    "proposal": {"won", "lost"},
    "lost": {"contacted"},   # a lost lead can be reopened
    "won": set(),
}
ALIASES = {
    "name": ("name", "full name", "fullname", "contact", "contact name"),
    "company": ("company", "organisation", "organization", "business"),
    "phone": ("phone", "mobile", "cell", "phone number", "mobile number", "contact number"),
    "email": ("email", "e-mail", "email address"),
}


class DeskError(Exception):
    """A refusal with a message a person can act on."""


def connect(url: str) -> psycopg.Connection:
    conn = psycopg.connect(url, autocommit=True)
    conn.execute("set search_path to leaddesk")
    return conn


def _event(conn, lead_id: int, kind: str, **detail) -> None:
    conn.execute("insert into lead_events(lead_id, kind, detail) values (%s,%s,%s)", (lead_id, kind, json.dumps(detail)))


def _column(header: list[str], key: str):
    lowered = {h.strip().lower(): h for h in header}
    for alias in ALIASES[key]:
        if alias in lowered:
            return lowered[alias]
    return None


def import_csv(conn, text: str, source: str, region: str = "PH") -> dict:
    """Load prospects from CSV text. A row whose phone or email is already known, in the file or in the desk,
    is skipped whole; the rest of the file still loads. Returns the batch counts."""
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    header = reader.fieldnames or []
    cols = {k: _column(header, k) for k in ALIASES}
    if not cols["phone"] and not cols["email"]:
        raise DeskError("the file needs a phone or an email column")
    counts = {"total": 0, "created": 0, "duplicate_in_file": 0, "duplicate_existing": 0, "invalid": 0}
    seen: set[tuple[str, str]] = set()
    batch_id = conn.execute("insert into import_batches(source, region) values (%s,%s) returning id",
                            (source, region)).fetchone()[0]
    for row in reader:
        if not any((v or "").strip() for v in row.values()):
            continue
        counts["total"] += 1
        phone = normalise_phone(row.get(cols["phone"]) if cols["phone"] else None, region)
        email = normalise_email(row.get(cols["email"]) if cols["email"] else None)
        if phone is None and email is None:
            counts["invalid"] += 1
            continue
        keys = [k for k in (("phone", phone), ("email", email)) if k[1]]
        if any(k in seen for k in keys):
            counts["duplicate_in_file"] += 1
            continue
        try:
            with conn.transaction():
                pid = conn.execute(
                    "insert into prospects(batch_id, name, company, phone_norm, email_norm) values (%s,%s,%s,%s,%s) "
                    "returning id",
                    (batch_id, (row.get(cols["name"]) or "").strip() or None if cols["name"] else None,
                     (row.get(cols["company"]) or "").strip() or None if cols["company"] else None,
                     phone, email)).fetchone()[0]
                for kind, value in keys:
                    conn.execute("insert into identities(kind, value, prospect_id) values (%s,%s,%s)", (kind, value, pid))
        except errors.UniqueViolation:
            counts["duplicate_existing"] += 1
            seen.update(keys)
            continue
        seen.update(keys)
        counts["created"] += 1
    conn.execute("update import_batches set total=%s, created=%s, duplicate_in_file=%s, duplicate_existing=%s, "
                 "invalid=%s where id=%s", (counts["total"], counts["created"], counts["duplicate_in_file"],
                                            counts["duplicate_existing"], counts["invalid"], batch_id))
    return {"batch_id": batch_id, **counts}


def search(conn, query: str, region: str = "PH", limit: int = 20) -> list[dict]:
    """Find leads and prospects by the end of a phone number (any spelling, at least 4 digits), or by text in
    the name, company or email. The text is matched literally: % and _ are not wildcards. A converted prospect
    is not listed: its lead is the live record."""
    query = (query or "").strip()
    if not query:
        return []
    digits = "".join(c for c in query if c.isdigit())
    numberish = re.fullmatch(r"[\d\s()+\-.]+", query) is not None
    full_number = normalise_phone(query, region) if numberish else None
    like = "%" + query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    rows = []
    for kind, table in (("lead", "leads"), ("prospect", "prospects")):
        extra = "stage" if kind == "lead" else "status"
        sql = (f"select id, name, company, phone_norm, email_norm, {extra} as state from {table} where "
               "(name ilike %(like)s or company ilike %(like)s or email_norm ilike %(like)s")
        params = {"like": like, "limit": limit}
        if numberish and len(digits) >= 4:
            sql += " or right(phone_norm, %(n)s) = %(digits)s or phone_norm = %(norm)s"
            params.update(n=len(digits), digits=digits, norm=full_number or "")
        sql += ")" + (" and status = 'new'" if kind == "prospect" else "") + " order by id limit %(limit)s"
        for r in conn.execute(sql, params).fetchall():
            rows.append({"kind": kind, "id": r[0], "name": r[1], "company": r[2], "phone": r[3], "email": r[4], "state": r[5]})
    return rows[:limit]


def convert(conn, prospect_id: int, owner_id: int | None = None) -> tuple[int, bool]:
    """Turn a prospect into a lead. Returns (lead_id, created). Converting twice returns the same lead."""
    with conn.transaction():
        row = conn.execute("select id, name, company, phone_norm, email_norm, status, "
                           "(select source from import_batches b where b.id = batch_id) "
                           "from prospects where id=%s for update", (prospect_id,)).fetchone()
        if row is None:
            raise DeskError(f"no prospect {prospect_id}")
        if row[5] == "converted":
            return conn.execute("select id from leads where prospect_id=%s", (prospect_id,)).fetchone()[0], False
        if owner_id is not None:
            _check_agent(conn, owner_id)
        lead_id = conn.execute(
            "insert into leads(prospect_id, name, company, phone_norm, email_norm, owner_id, source) "
            "values (%s,%s,%s,%s,%s,%s,%s) returning id", (row[0], row[1], row[2], row[3], row[4], owner_id, row[6])
        ).fetchone()[0]
        conn.execute("update identities set lead_id=%s, prospect_id=null where prospect_id=%s", (lead_id, prospect_id))
        conn.execute("update prospects set status='converted' where id=%s", (prospect_id,))
        _event(conn, lead_id, "converted", prospect_id=prospect_id, owner_id=owner_id)
        return lead_id, True


def _check_agent(conn, agent_id: int) -> None:
    row = conn.execute("select active from agents where id=%s", (agent_id,)).fetchone()
    if row is None:
        raise DeskError(f"no agent {agent_id}")
    if not row[0]:
        raise DeskError(f"agent {agent_id} is not active")


def assign(conn, lead_id: int, agent_id: int) -> None:
    with conn.transaction():
        _check_agent(conn, agent_id)
        old = conn.execute("select owner_id from leads where id=%s for update", (lead_id,)).fetchone()
        if old is None:
            raise DeskError(f"no lead {lead_id}")
        conn.execute("update leads set owner_id=%s, updated_at=now() where id=%s", (agent_id, lead_id))
        _event(conn, lead_id, "assigned", from_owner=old[0], to_owner=agent_id)


def set_stage(conn, lead_id: int, stage: str) -> None:
    if stage not in STAGES:
        raise DeskError(f"unknown stage {stage!r}")
    with conn.transaction():
        row = conn.execute("select stage from leads where id=%s for update", (lead_id,)).fetchone()
        if row is None:
            raise DeskError(f"no lead {lead_id}")
        if stage not in NEXT_STAGES[row[0]]:
            raise DeskError(f"a lead in {row[0]} can not go to {stage}")
        conn.execute("update leads set stage=%s, updated_at=now() where id=%s", (stage, lead_id))
        if stage in ("won", "lost"):
            conn.execute("update callbacks set done_at=now() where lead_id=%s and done_at is null", (lead_id,))
        _event(conn, lead_id, "stage", from_stage=row[0], to_stage=stage)


def add_note(conn, lead_id: int, author_id: int, body: str) -> int:
    if not (body or "").strip():
        raise DeskError("a note needs text")
    with conn.transaction():
        _check_agent(conn, author_id)
        if conn.execute("select 1 from leads where id=%s", (lead_id,)).fetchone() is None:
            raise DeskError(f"no lead {lead_id}")
        note_id = conn.execute("insert into lead_notes(lead_id, author_id, body) values (%s,%s,%s) returning id",
                               (lead_id, author_id, body.strip())).fetchone()[0]
        _event(conn, lead_id, "note", note_id=note_id, author_id=author_id)
        return note_id


def schedule_callback(conn, lead_id: int, due_at: datetime, owner_id: int | None = None, reason: str = "") -> int:
    """Set the lead's callback. A lead has at most one open callback; scheduling again moves it."""
    if due_at.tzinfo is None:
        raise DeskError("a callback time needs a time zone")
    with conn.transaction():
        row = conn.execute("select stage, owner_id from leads where id=%s for update", (lead_id,)).fetchone()
        if row is None:
            raise DeskError(f"no lead {lead_id}")
        if row[0] in ("won", "lost"):
            raise DeskError(f"a lead in {row[0]} takes no callback")
        who = owner_id if owner_id is not None else row[1]
        if who is not None:
            _check_agent(conn, who)
        open_cb = conn.execute("select id from callbacks where lead_id=%s and done_at is null", (lead_id,)).fetchone()
        if open_cb:
            conn.execute("update callbacks set due_at=%s, owner_id=%s, reason=%s where id=%s",
                         (due_at, who, reason, open_cb[0]))
            cb_id = open_cb[0]
        else:
            cb_id = conn.execute("insert into callbacks(lead_id, owner_id, due_at, reason) values (%s,%s,%s,%s) "
                                 "returning id", (lead_id, who, due_at, reason)).fetchone()[0]
        _event(conn, lead_id, "callback_set", callback_id=cb_id, due_at=due_at.isoformat())
        return cb_id


def due_callbacks(conn, now: datetime, owner_id: int | None = None, limit: int = 50) -> list[dict]:
    """Open callbacks due at or before `now`, oldest first."""
    sql = ("select c.id, c.lead_id, c.owner_id, c.due_at, c.reason, l.name from callbacks c "
           "join leads l on l.id = c.lead_id where c.done_at is null and c.due_at <= %s")
    params: list = [now]
    if owner_id is not None:
        sql += " and c.owner_id = %s"
        params.append(owner_id)
    sql += " order by c.due_at, c.id limit %s"
    params.append(limit)
    return [dict(zip(("id", "lead_id", "owner_id", "due_at", "reason", "name"), r))
            for r in conn.execute(sql, params).fetchall()]


def complete_callback(conn, callback_id: int, now: datetime) -> bool:
    """True when this call closed it; False when it was already done."""
    with conn.transaction():
        row = conn.execute("update callbacks set done_at=%s where id=%s and done_at is null returning lead_id",
                           (now, callback_id)).fetchone()
        if row:
            _event(conn, row[0], "callback_done", callback_id=callback_id)
        return row is not None


def attach_recording(conn, caller_phone: str, recording_ref: str, started_at: datetime, duration_s: int,
                     region: str = "PH") -> dict:
    """Store a call recording by reference and link it to the lead that owns the caller's number, in any
    spelling. A number that is not a lead yet (unknown, or still a prospect) is stored unlinked and linked later
    by `rematch_recordings`. The same reference with the same call returns the first row; the same reference
    for another call is refused. Returns {id, lead_id, created}."""
    ref = (recording_ref or "").strip()
    if not ref:
        raise DeskError("a recording needs a reference")
    if started_at.tzinfo is None:
        raise DeskError("a call time needs a time zone")
    if duration_s < 0:
        raise DeskError("a call can not last a negative time")
    phone = normalise_phone(caller_phone, region)
    if not phone:
        raise DeskError("the caller number is not usable")
    with conn.transaction():
        owner = conn.execute("select lead_id from identities where kind='phone' and value=%s", (phone,)).fetchone()
        lead_id = owner[0] if owner else None
        row = conn.execute(
            "insert into call_recordings(recording_ref, caller_phone, started_at, duration_s, lead_id) "
            "values (%s,%s,%s,%s,%s) on conflict (recording_ref) do nothing returning id",
            (ref, phone, started_at, duration_s, lead_id)).fetchone()
        if row is None:
            first = conn.execute("select id, caller_phone, started_at, lead_id from call_recordings "
                                 "where recording_ref=%s", (ref,)).fetchone()
            if first[1] != phone or first[2] != started_at:
                raise DeskError(f"recording {ref} already holds another call")
            return {"id": first[0], "lead_id": first[3], "created": False}
        if lead_id is not None:
            _event(conn, lead_id, "recording", recording_id=row[0], recording_ref=ref)
        return {"id": row[0], "lead_id": lead_id, "created": True}


def rematch_recordings(conn) -> int:
    """Link the recordings whose caller has become a lead since they arrived. Returns how many were linked."""
    with conn.transaction():
        rows = conn.execute(
            "update call_recordings r set lead_id = i.lead_id from identities i "
            "where r.lead_id is null and i.kind = 'phone' and i.value = r.caller_phone and i.lead_id is not null "
            "returning r.id, i.lead_id").fetchall()
        for recording_id, lead_id in rows:
            _event(conn, lead_id, "recording", recording_id=recording_id, linked_late=True)
        return len(rows)


def recordings_for(conn, lead_id: int) -> list[dict]:
    """The lead's recordings, earliest call first."""
    return [dict(zip(("id", "recording_ref", "caller_phone", "started_at", "duration_s"), r))
            for r in conn.execute("select id, recording_ref, caller_phone, started_at, duration_s from call_recordings "
                                  "where lead_id=%s order by started_at, id", (lead_id,)).fetchall()]


def pipeline_counts(conn) -> dict[str, int]:
    counts = {s: 0 for s in STAGES}
    for stage, n in conn.execute("select stage, count(*) from leads group by stage").fetchall():
        counts[stage] = n
    return counts


def init_schema(url: str) -> bool:
    """Create the schema when it is not there yet. Returns True when this call made it."""
    schema = (pathlib.Path(__file__).parent.parent / "schema.sql").read_text(encoding="utf-8")
    with psycopg.connect(url, autocommit=True) as admin:
        with admin.transaction():
            admin.execute("select pg_advisory_xact_lock(hashtext('leaddesk.schema'))")  # two starting processes make one
            if admin.execute("select 1 from pg_namespace where nspname='leaddesk'").fetchone():
                return False
            admin.execute(schema)
    return True


def add_agent(conn, name: str) -> int:
    name = (name or "").strip()
    if not name:
        raise DeskError("an agent needs a name")
    row = conn.execute("insert into agents(name) values (%s) on conflict (name) do nothing returning id", (name,)).fetchone()
    if row is None:
        raise DeskError(f"there is already an agent called {name}")
    return row[0]


def agents(conn) -> list[dict]:
    return [{"id": i, "name": n} for i, n in conn.execute("select id, name from agents where active order by name").fetchall()]


def recent(conn, limit: int = 15) -> list[dict]:
    """The newest leads and unconverted prospects, newest first."""
    rows = conn.execute(
        "(select 'lead', id, name, company, phone_norm, email_norm, stage, created_at from leads) union all "
        "(select 'prospect', id, name, company, phone_norm, email_norm, status, created_at from prospects where status='new') "
        "order by 8 desc, 2 desc limit %s", (limit,)).fetchall()
    return [dict(zip(("kind", "id", "name", "company", "phone", "email", "state"), r[:7])) for r in rows]


def lead_detail(conn, lead_id: int) -> dict:
    """Everything the lead page shows: the lead, its open callback, notes, recordings and history."""
    row = conn.execute("select l.id, l.name, l.company, l.phone_norm, l.email_norm, l.stage, l.source, a.name "
                       "from leads l left join agents a on a.id = l.owner_id where l.id=%s", (lead_id,)).fetchone()
    if row is None:
        raise DeskError(f"no lead {lead_id}")
    lead = dict(zip(("id", "name", "company", "phone", "email", "stage", "source", "owner"), row))
    lead["callback"] = conn.execute("select id, due_at, reason from callbacks where lead_id=%s and done_at is null",
                                    (lead_id,)).fetchone()
    lead["notes"] = conn.execute("select n.created_at, a.name, n.body from lead_notes n join agents a on a.id = n.author_id "
                                 "where n.lead_id=%s order by n.id", (lead_id,)).fetchall()
    lead["recordings"] = recordings_for(conn, lead_id)
    lead["events"] = conn.execute("select at, kind, detail from lead_events where lead_id=%s order by id", (lead_id,)).fetchall()
    return lead
