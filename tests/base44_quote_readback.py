#!/usr/bin/env python3
# LIFESPAN: permanent
"""Reads back one quote request that came from the Base44 getaway calculator (docs/base44-quote-intake.md).

A visitor submits the quote form on the published Base44 app. Its backend function writes a contact, a note
and an opportunity into the HighLevel developer sandbox (sub-account ASC Test Tenant B). This script then
asks the HighLevel API what is really there and fails when any of the three is missing or wrong.

Opt in: BASE44_QUOTE_PIT_FILE names a file holding BASE44_QUOTE_PIT=<location token> (a token with only the
contacts and opportunities scopes). Without it the script says so and exits 2, so CI never runs it. The
contact list is eventually consistent after a write, so the lookup retries for up to 90 seconds.

  python tests/base44_quote_readback.py --email name@example.com --total 853.44 --room "Palm Cove Studio" \
      --nights 3 --guests 2 --out docs/test-runs/base44-quote-2026-12-15-1.json
"""
import argparse
import json
import os
import re
import sys
import time
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import ghl_setup as g  # noqa: E402

LOC = "1VrYtmTq0g67GfzDixqN"
PIPELINE_ID = "N36fXdPJatf68zFUd0ZB"
STAGE_NAME = "New enquiry"
SOURCE = "Base44 Cove Harbor calculator"
TAG = "base44-quote"


def need_token():
    path = os.environ.get("BASE44_QUOTE_PIT_FILE")
    if not path:
        print("BASE44_QUOTE_PIT_FILE is not set, so the live read-back is skipped (exit 2).")
        sys.exit(2)
    m = re.search(r"BASE44_QUOTE_PIT=(\S+)", Path(path).read_text(encoding="utf-8"))
    if not m:
        print("no BASE44_QUOTE_PIT line in the token file")
        sys.exit(2)
    return m.group(1)


def money_equal(a, b):
    return abs(float(a) - float(b)) < 0.005


def check_contact(contact, email):
    problems = []
    if (contact.get("email") or "").lower() != email.lower():
        problems.append("email is %r" % contact.get("email"))
    if TAG not in (contact.get("tags") or []):
        problems.append("tag %s missing, tags are %r" % (TAG, contact.get("tags")))
    if contact.get("source") != SOURCE:
        problems.append("source is %r, not %r" % (contact.get("source"), SOURCE))
    if contact.get("locationId") != LOC:
        problems.append("locationId is %r" % contact.get("locationId"))
    return problems


def check_notes(notes, room, nights, guests, total):
    """One note must carry the room, the nights, the guests and the total the visitor saw."""
    for n in notes:
        body = n.get("body") or ""
        if room in body and str(nights) in body and str(guests) in body and ("%.2f" % float(total)) in body.replace(",", ""):
            return []
    return ["no note names %s, %s nights, %s guests and a total of %.2f" % (room, nights, guests, float(total))]


def check_opportunity(opps, contact_id, room, nights, total):
    problems = []
    # an upsert can land on an older test contact (same phone), so only the quote pipeline counts
    opps = [o for o in opps if o.get("pipelineId") == PIPELINE_ID]
    if len(opps) != 1:
        return ["%d opportunities in the quote pipeline for the contact, expected 1" % len(opps)]
    o = opps[0]
    if (o.get("contact") or {}).get("id") != contact_id and o.get("contactId") != contact_id:
        problems.append("opportunity is not linked to the contact")
    if o.get("status") != "open":
        problems.append("status is %r" % o.get("status"))
    if not money_equal(o.get("monetaryValue") or 0, total):
        problems.append("monetaryValue is %r, not %s" % (o.get("monetaryValue"), total))
    if room not in (o.get("name") or "") or str(nights) not in (o.get("name") or ""):
        problems.append("name is %r" % o.get("name"))
    return problems


def find_contact(c, email, wait=90):
    """The duplicate lookup by email is a direct read; the list index lags a few seconds behind a write."""
    deadline = time.monotonic() + wait
    while True:
        st, body = c.request("GET", "/contacts/search/duplicate?locationId=%s&email=%s" % (LOC, urllib.parse.quote(email)))
        if st == 200 and (body or {}).get("contact"):
            return body["contact"]
        if time.monotonic() > deadline:
            raise g.CheckFailed("no contact with email %s after %d s (last answer %s %s)" % (email, wait, st, json.dumps(body)[:160]))
        time.sleep(3)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--email", required=True)
    ap.add_argument("--total", required=True)
    ap.add_argument("--room", required=True)
    ap.add_argument("--nights", required=True)
    ap.add_argument("--guests", required=True)
    ap.add_argument("--out")
    a = ap.parse_args()
    token = need_token()
    c = g.Client(token)
    run = {"at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "email": a.email,
           "sent": {"room": a.room, "nights": a.nights, "guests": a.guests, "total": a.total}, "checks": []}
    problems = []

    contact = find_contact(c, a.email)
    cid = contact["id"]
    st, body = c.request("GET", "/contacts/%s" % cid)
    full = (body or {}).get("contact") or {}
    p = check_contact(full, a.email)
    run["checks"].append({"what": "contact read by id", "status": st, "id": cid, "tags": full.get("tags"), "source": full.get("source"), "problems": p})
    problems += p

    st, body = c.request("GET", "/contacts/%s/notes" % cid)
    notes = (body or {}).get("notes") or []
    p = check_notes(notes, a.room, a.nights, a.guests, a.total)
    run["checks"].append({"what": "note on the contact", "status": st, "count": len(notes), "first": (notes[0].get("body") if notes else None), "problems": p})
    problems += p

    st, body = c.request("GET", "/opportunities/search?location_id=%s&contact_id=%s" % (LOC, cid))
    opps = (body or {}).get("opportunities") or []
    p = check_opportunity(opps, cid, a.room, a.nights, a.total)
    run["checks"].append({"what": "opportunity for the contact", "status": st, "count": len(opps),
                          "name": opps[0].get("name") if opps else None, "monetaryValue": opps[0].get("monetaryValue") if opps else None,
                          "problems": p})
    problems += p

    run["result"] = "PASS" if not problems else "FAIL"
    text = json.dumps(run, indent=2)
    if a.out:
        Path(a.out).parent.mkdir(parents=True, exist_ok=True)
        Path(a.out).write_text(text + "\n", encoding="utf-8")
    print(text)
    sys.exit(0 if not problems else 1)


if __name__ == "__main__":
    main()
