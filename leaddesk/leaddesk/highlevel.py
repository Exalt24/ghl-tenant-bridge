"""Bring the contacts of a HighLevel sub-account onto the desk, through the same import and duplicate rules as a file.

Reads only. It needs a private integration token with contacts.readonly and the sub-account's location id.
"""
from __future__ import annotations

import csv
import io
import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Callable

from .desk import DeskError, import_csv

API = "https://services.leadconnectorhq.com/contacts/"
VERSION = "2021-07-28"
MAX_PAGES = 100  # 100 contacts a page


def _get(url: str, token: str) -> dict:
    request = urllib.request.Request(url, headers={"Authorization": "Bearer " + token, "Version": VERSION,
                                                   "Accept": "application/json", "User-Agent": "leaddesk/1.0"})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:  # the status says what to fix; the body may echo the request
        raise DeskError("HighLevel answered %d" % exc.code) from None
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        raise DeskError("HighLevel could not be read (%s)" % type(exc).__name__) from None


def fetch_contacts(token: str, location_id: str, get: Callable[[str, str], dict] = _get) -> list[dict]:
    """Every contact of the location, following the cursor the API returns."""
    query = {"locationId": location_id, "limit": 100}
    contacts: list[dict] = []
    for _ in range(MAX_PAGES):
        page = get(API + "?" + urllib.parse.urlencode(query), token)
        rows = page.get("contacts") or []
        contacts.extend(rows)
        meta = page.get("meta") or {}
        if len(rows) < query["limit"] or not meta.get("startAfterId"):
            break
        query.update(startAfterId=meta["startAfterId"], startAfter=meta.get("startAfter"))
    return contacts


def as_csv(contacts: list[dict]) -> str:
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["name", "company", "phone", "email"])
    for c in contacts:
        name = " ".join(p for p in (c.get("firstName"), c.get("lastName")) if p) or c.get("contactName") or c.get("name") or ""
        writer.writerow([name, c.get("companyName") or "", c.get("phone") or "", c.get("email") or ""])
    return out.getvalue()


def import_contacts(conn, token: str, location_id: str, region: str = "PH", get: Callable[[str, str], dict] = _get) -> dict:
    """Fetch and import. Running it again creates nothing new: known phones and emails are skipped."""
    return import_csv(conn, as_csv(fetch_contacts(token, location_id, get)), "HighLevel", region)
