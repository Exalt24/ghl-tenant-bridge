"""Where a Pipedrive sales pipeline is stuck, from the v2 API. Read only, standard library only.

Per stage: open deals, deals nobody has contacted, deals with no next step and deals sitting past a day limit.
Set PIPEDRIVE_API_TOKEN and run `python report.py`. PIPEDRIVE_BASE_URL points it at another server.
"""
import json
import os
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timezone

BASE_URL = "https://api.pipedrive.com/api/v2"
PAGE_SIZE = 500
COUNT_FIELDS = "done_activities_count,undone_activities_count"


def fetch_all(path, params, token, base_url=BASE_URL):
    """Every item of a list endpoint, following next_cursor until it is null."""
    items, cursor, seen = [], None, set()
    while True:
        query = dict(params, limit=PAGE_SIZE)
        if cursor:
            query["cursor"] = cursor
        url = "%s%s?%s" % (base_url, path, urllib.parse.urlencode(query))
        request = urllib.request.Request(url, headers={"x-api-token": token, "Accept": "application/json"})
        with urllib.request.urlopen(request, timeout=30) as response:
            body = json.load(response)
        if not body.get("success"):
            raise RuntimeError("Pipedrive refused %s: %s" % (path, body.get("error")))
        items.extend(body.get("data") or [])
        cursor = (body.get("additional_data") or {}).get("next_cursor")
        if not cursor:
            return items
        if cursor in seen:
            raise RuntimeError("Pipedrive sent the same cursor twice on %s" % path)
        seen.add(cursor)


def parse_time(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def build_report(deals, stages, now, stalled_after_days=7):
    rows = {
        stage["id"]: {"stage": stage["name"], "order": (stage.get("pipeline_id"), stage.get("order_nr")),
                      "open": 0, "never_contacted": 0, "no_next_step": 0, "stalled": []}
        for stage in stages
    }
    won = lost = 0
    for deal in deals:
        if deal["status"] == "won":
            won += 1
        elif deal["status"] == "lost":
            lost += 1
        if deal["status"] != "open":
            continue
        row = rows.get(deal["stage_id"])
        if row is None:
            raise RuntimeError("deal %s is in stage %s, which /stages did not return" % (deal["id"], deal["stage_id"]))
        row["open"] += 1
        # A missing count is unknown, not zero, so it raises instead of reporting a lead as ignored.
        if deal["done_activities_count"] == 0:
            row["never_contacted"] += 1
        if deal["undone_activities_count"] == 0:
            row["no_next_step"] += 1
        since = parse_time(deal.get("stage_change_time") or deal["add_time"])
        days = (now - since).days
        if days > stalled_after_days:
            row["stalled"].append({"id": deal["id"], "title": deal["title"], "days": days})
    for row in rows.values():
        row["stalled"].sort(key=lambda item: -item["days"])
    closed = won + lost
    return {"stages": [row for row in sorted(rows.values(), key=lambda r: r["order"])],
            "won": won, "lost": lost, "win_rate": round(won / closed, 3) if closed else None}


def to_text(report):
    lines = ["%-24s %5s %15s %13s %8s" % ("Stage", "Open", "Never contacted", "No next step", "Stalled")]
    for row in report["stages"]:
        lines.append("%-24s %5d %15d %13d %8d" % (row["stage"][:24], row["open"], row["never_contacted"],
                                                  row["no_next_step"], len(row["stalled"])))
    rate = "no closed deals yet" if report["win_rate"] is None else "%.0f%%" % (report["win_rate"] * 100)
    lines.append("Won %d, lost %d, win rate %s" % (report["won"], report["lost"], rate))
    return "\n".join(lines)


def main():
    token = os.environ.get("PIPEDRIVE_API_TOKEN")
    if not token:
        print("Set PIPEDRIVE_API_TOKEN first.", file=sys.stderr)
        return 2
    base_url = os.environ.get("PIPEDRIVE_BASE_URL", BASE_URL)
    stages = fetch_all("/stages", {}, token, base_url)
    deals = fetch_all("/deals", {"include_fields": COUNT_FIELDS}, token, base_url)
    print(to_text(build_report(deals, stages, datetime.now(timezone.utc))))
    return 0


if __name__ == "__main__":
    sys.exit(main())
