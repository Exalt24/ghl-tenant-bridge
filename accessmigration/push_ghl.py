"""Send the cleaned contacts to one HighLevel sub-account with POST /contacts/upsert, then read each
one back by id. Upsert matches on the sub-account's own duplicate rule, so a second run updates and
does not duplicate. Nothing is sent without --write.

    python push_ghl.py out/crm_contacts.csv                 list what would be sent
    GHL_PIT=... GHL_LOCATION_ID=... python push_ghl.py out/crm_contacts.csv --write
"""
import argparse
import csv
import json
import os
import time
import urllib.error
import urllib.request

BASE = "https://services.leadconnectorhq.com"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")


def call(method, url, token, body=None, sleep=time.sleep, retries=3):
    request = urllib.request.Request(url, method=method, data=json.dumps(body).encode() if body else None, headers={
        "Authorization": "Bearer " + token, "Version": "2021-07-28", "Accept": "application/json",
        "Content-Type": "application/json", "User-Agent": UA})
    for attempt in range(retries + 1):
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return json.loads(response.read().decode() or "{}")
        except urllib.error.HTTPError as error:
            if error.code in (429, 502, 503, 504) and attempt < retries:
                sleep(2 ** attempt)
                continue
            raise RuntimeError(f"HTTP {error.code} on {method} {url.split('?')[0]}: "
                               f"{error.read().decode(errors='replace')[:200]}") from None


def payload(row, location_id):
    body = {"locationId": location_id, "firstName": row["First Name"], "lastName": row["Last Name"],
            "phone": row["Phone"], "email": row["Email"], "city": row["City"],
            "tags": [row["Tags"]], "source": "Access migration"}
    return {key: value for key, value in body.items() if value not in ("", None)}


def push(rows, token, location_id, base=BASE, sleep=time.sleep, gap=0.45):
    """Returns (sent, problems). A contact counts as sent only when the read back holds the same phone and email."""
    sent, problems = [], []
    for row in rows:
        try:
            sleep(gap)
            answer = call("POST", base + "/contacts/upsert", token, payload(row, location_id), sleep)
            contact_id = answer["contact"]["id"]
            sleep(gap)
            stored = call("GET", f"{base}/contacts/{contact_id}", token, sleep=sleep)["contact"]
        except (RuntimeError, KeyError, urllib.error.URLError) as error:
            problems.append((row["Legacy Id"], str(error)))
            continue
        wrong = [name for name, want, got in (("phone", row["Phone"], stored.get("phone")),
                                              ("email", row["Email"], stored.get("email")))
                 if want and (got or "").lower() != want.lower()]
        if wrong:
            problems.append((row["Legacy Id"], "read back differs on " + " and ".join(wrong)))
        else:
            sent.append((row["Legacy Id"], contact_id, bool(answer.get("new"))))
    return sent, problems


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("csv_file")
    parser.add_argument("--write", action="store_true", help="really send; without it nothing leaves this machine")
    args = parser.parse_args(argv)
    with open(args.csv_file, newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    if not args.write:
        for row in rows:
            print(f"would upsert legacy {row['Legacy Id']}: {row['First Name']} {row['Last Name']}")
        return 0
    token, location = os.environ.get("GHL_PIT"), os.environ.get("GHL_LOCATION_ID")
    if not token or not location:
        parser.error("--write needs GHL_PIT and GHL_LOCATION_ID")
    sent, problems = push(rows, token, location)
    print(f"{len(sent)} of {len(rows)} sent and read back ({sum(1 for _, _, new in sent if new)} new)")
    for legacy_id, reason in problems:
        print(f"FAILED legacy {legacy_id}: {reason}")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
