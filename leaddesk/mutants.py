"""Mutation check: copy the lead desk, break one guard in the copy, and require the suite to go red.

    DATABASE_URL_TEST=postgresql://... python mutants.py     # exit 1 if any mutant survives

The working tree is never edited. Each pattern must occur exactly once in its file, so a refactor that
moves a guard fails loudly instead of silently dropping the mutant.
"""
from __future__ import annotations

import os
import pathlib
import shutil
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).parent

MUTANTS = [
    # normalise.py
    ("leaddesk/normalise.py", 'full = cc + digits[1:]', 'full = cc + digits', "phone: leading 0 kept after the country code"),
    ("leaddesk/normalise.py", 'elif digits.startswith("00"):', 'elif False:', "phone: 00 prefix not read as a country code"),
    ("leaddesk/normalise.py", 'if not 8 <= len(full) <= 15 or full.startswith("0"):', 'if False:', "phone: length and leading zero not checked"),
    ("leaddesk/normalise.py", 'text = raw.strip().lower()', 'text = raw.strip()', "email: not lower cased"),
    # desk.py, import
    ("leaddesk/desk.py", 'if any(k in seen for k in keys):', 'if False:', "import: duplicates inside the file not caught"),
    ("leaddesk/desk.py", 'except errors.UniqueViolation:', 'except errors.CheckViolation:', "import: a row already on the desk aborts the batch"),
    ("leaddesk/desk.py", 'if phone is None and email is None:', 'if False:', "import: a row with no usable key is stored"),
    ("leaddesk/desk.py", 'if not cols["phone"] and not cols["email"]:', 'if False:', "import: a file with no phone or email column accepted"),
    # desk.py, search
    ("leaddesk/desk.py", 'if numberish and len(digits) >= 4:', 'if numberish and len(digits) >= 1:', "search: one digit matches a number"),
    ("leaddesk/desk.py", ' or right(phone_norm, %(n)s) = %(digits)s or phone_norm = %(norm)s"', ' or phone_norm = %(norm)s"', "search: last digits of a number not matched"),
    ("leaddesk/desk.py", r'.replace("%", "\\%")', '', "search: percent sign is a wildcard"),
    ("leaddesk/desk.py", '(" and status = \'new\'" if kind == "prospect" else "")', '""', "search: converted prospect listed beside its lead"),
    # desk.py, convert and work
    ("leaddesk/desk.py", 'if row[5] == "converted":', 'if False:', "convert: converting twice makes a second lead"),
    ("leaddesk/desk.py", 'from prospects where id=%s for update"', 'from prospects where id=%s"', "convert: prospect row not locked"),
    ("leaddesk/desk.py", 'update identities set lead_id=%s, prospect_id=null where prospect_id=%s', 'update identities set lead_id=%s where prospect_id=%s', "convert: claim not moved off the prospect"),
    ("leaddesk/desk.py", 'if not row[0]:', 'if False:', "agents: an inactive agent can be used"),
    ("leaddesk/desk.py", 'if stage not in NEXT_STAGES[row[0]]:', 'if False:', "stage: any jump allowed"),
    ("leaddesk/desk.py", 'if stage in ("won", "lost"):', 'if False:', "stage: closing a lead leaves its callback open"),
    ("leaddesk/desk.py", 'if not (body or "").strip():', 'if False:', "note: blank text reaches the database"),
    ("leaddesk/desk.py", 'if due_at.tzinfo is None:', 'if False:', "callback: a time without a zone accepted"),
    ("leaddesk/desk.py", 'if row[0] in ("won", "lost"):', 'if False:', "callback: a closed lead takes a callback"),
    ("leaddesk/desk.py", 'if open_cb:', 'if False:', "callback: scheduling again makes a second open callback"),
    ("leaddesk/desk.py", 'c.due_at <= %s', 'c.due_at < %s', "callback: due exactly now not listed"),
    ("leaddesk/desk.py", 'sql += " and c.owner_id = %s"', 'sql += " and c.owner_id is not null"', "callback: agent filter ignored"),
    ("leaddesk/desk.py", 'where id=%s and done_at is null returning lead_id', 'where id=%s returning lead_id', "callback: completing twice reports success"),
    # desk.py, call recordings
    ("leaddesk/desk.py", 'if not ref:', 'if False:', "recording: a blank reference accepted"),
    ("leaddesk/desk.py", 'if started_at.tzinfo is None:', 'if False:', "recording: a call time without a zone accepted"),
    ("leaddesk/desk.py", 'if duration_s < 0:', 'if False:', "recording: a negative duration accepted"),
    ("leaddesk/desk.py", 'if not phone:', 'if False:', "recording: an unusable caller number accepted"),
    ("leaddesk/desk.py", 'lead_id = owner[0] if owner else None', 'lead_id = None', "recording: never linked to the lead"),
    ("leaddesk/desk.py", 'if first[1] != phone or first[2] != started_at:', 'if False:', "recording: another call under a used reference accepted"),
    ("leaddesk/desk.py", 'and i.lead_id is not null', '', "recording: a prospect's number counts as a lead when linking late"),
    ("leaddesk/desk.py", 'r.lead_id is null and i.kind', 'i.kind', "recording: late linking moves a recording that is already linked"),
    # schema.sql
    ("schema.sql", 'check (duration_s >= 0)', 'check (duration_s is not null)', "database: a negative duration accepted"),
    ("schema.sql", 'before update on call_recordings', 'before delete on call_recordings', "database: a linked recording can be moved to another lead"),
    ("schema.sql", '  primary key (kind, value),\n', '  unique (kind, value, prospect_id, lead_id),\n', "database: a number or email can be claimed twice"),
    ("schema.sql", 'check (num_nonnulls(prospect_id, lead_id) = 1)', 'check (num_nonnulls(prospect_id, lead_id) >= 1)', "database: an identity can belong to a prospect and a lead"),
    ("schema.sql", 'create unique index one_open_callback_per_lead', 'create index one_open_callback_per_lead', "database: two open callbacks per lead"),
    ("schema.sql", 'before update or delete on lead_notes', 'before update on lead_notes', "database: notes can be deleted"),
    ("schema.sql", 'before update or delete on lead_events', 'before delete on lead_events', "database: events can be rewritten"),
    ("schema.sql", "check (stage in ('new', 'contacted', 'qualified', 'proposal', 'won', 'lost'))", "check (stage <> '')", "database: any stage text accepted"),
    ("schema.sql", 'body text not null check (length(btrim(body)) > 0),', 'body text not null,', "database: blank note accepted"),
    # web.py, highlevel.py
    ("leaddesk/web.py", 'if not hmac.compare_digest(given.encode(), password.encode()):', 'if False:', "web: any password accepted"),
    ("leaddesk/web.py", 'if request.method == "POST" and origin and', 'if False and', "web: a form from another site accepted"),
    ("leaddesk/web.py", 'if not password:', 'if False:', "web: served with no password"),
    ("leaddesk/web.py", 'if len(data) > MAX_UPLOAD:', 'if False:', "web: any size of upload accepted"),
    ("leaddesk/web.py", 'return html.escape("" if value is None else str(value), quote=True)', 'return "" if value is None else str(value)', "web: nothing escaped"),
    ("leaddesk/web.py", 'linked = desk.rematch_recordings(conn)', 'linked = 0', "web: early recordings not linked on conversion"),
    ("leaddesk/desk.py", 'raise DeskError(f"there is already an agent called {name}")', 'return 0', "agents: a repeated name passes silently"),
    ("leaddesk/highlevel.py", 'query.update(startAfterId=meta["startAfterId"], startAfter=meta.get("startAfter"))', 'pass', "highlevel: the cursor is not followed"),
]


def run_suite(work: pathlib.Path) -> bool:
    r = subprocess.run([sys.executable, "-m", "pytest", "-x", "-q", "-p", "no:cacheprovider", "-W", "ignore"],
                       cwd=work, capture_output=True, text=True, env={**os.environ, "LEADDESK_REQUIRE_PG": "1"})
    return r.returncode == 0


def main() -> int:
    if not os.environ.get("DATABASE_URL_TEST"):
        print("DATABASE_URL_TEST is not set")
        return 2
    skip = shutil.ignore_patterns("__pycache__", ".pytest_cache", "*.pyc", ".venv", "mutants.py")
    survivors = []
    with tempfile.TemporaryDirectory() as tmp:
        base = pathlib.Path(tmp) / "base"
        shutil.copytree(ROOT, base, ignore=skip)
        assert run_suite(base), "the suite must pass before it is mutated"
        for fname, old, new, name in MUTANTS:
            text = (base / fname).read_text(encoding="utf-8")
            if text.count(old) != 1:
                print(f"BAD MUTANT (pattern found {text.count(old)} times): {name}")
                return 2
            work = pathlib.Path(tmp) / "work"
            shutil.copytree(base, work, ignore=skip)
            (work / fname).write_text(text.replace(old, new), encoding="utf-8")
            caught = not run_suite(work)
            shutil.rmtree(work)
            print(("caught   " if caught else "SURVIVED ") + name, flush=True)
            if not caught:
                survivors.append(name)
    print(f"{len(MUTANTS) - len(survivors)} of {len(MUTANTS)} breakages caught")
    return 1 if survivors else 0


if __name__ == "__main__":
    sys.exit(main())
