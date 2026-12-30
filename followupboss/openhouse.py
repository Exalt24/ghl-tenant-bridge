"""Open house sign-in for Follow Up Boss: a QR code per listing, a form, and one action plan per visitor.

`python openhouse.py qr listings.json --base-url https://example.test` writes one QR code per listing.
`python openhouse.py serve listings.json` serves the form those codes open.
The API key is read from FUB_API_KEY. FUB_BASE_URL points it at another server.
"""
import argparse
import base64
import html
import json
import os
import pathlib
import sys
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE_URL = "https://api.followupboss.com/v1"
EVENT_TYPE = "Visited Open House"
MAX_BODY = 10_000


class Client:
    def __init__(self, key, base_url=BASE_URL, system="open-house-signin", system_key=None):
        self.base_url = base_url
        self.system = system
        token = base64.b64encode((key + ":").encode()).decode()
        self.headers = {"Authorization": "Basic " + token, "Accept": "application/json",
                        "Content-Type": "application/json", "X-System": system}
        if system_key:
            self.headers["X-System-Key"] = system_key

    def call(self, method, path, params=None, body=None):
        url = self.base_url + path + ("?" + urllib.parse.urlencode(params) if params else "")
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(url, data=data, headers=self.headers, method=method)
        with urllib.request.urlopen(request, timeout=30) as response:
            text = response.read()
            return response.status, json.loads(text) if text else {}


def on_plan(client, person_id, plan_id):
    """True when the person has ever been put on this plan, whatever its status is now."""
    offset = 0
    while True:
        _, body = client.call("GET", "/actionPlansPeople", {"personId": person_id, "limit": 100, "offset": offset})
        rows = body.get("actionPlansPeople") or []
        if any(row["actionPlanId"] == plan_id for row in rows):
            return True
        offset += len(rows)
        if not rows or offset >= body["_metadata"]["total"]:
            return False


def sign_in(client, visit, listing):
    """Sends the visit in as an event, then starts the listing's plan once, only with consent."""
    email = visit.get("email", "").strip().lower()
    first = visit.get("first_name", "").strip()
    if "@" not in email or not first:
        raise ValueError("a first name and an email are needed")
    person = {"firstName": first, "lastName": visit.get("last_name", "").strip(),
              "emails": [{"value": email}], "tags": ["Open house", listing["id"]]}
    if visit.get("phone", "").strip():
        person["phones"] = [{"value": visit["phone"].strip()}]
    status, _ = client.call("POST", "/events", body={
        "source": "Open house QR", "system": client.system, "type": EVENT_TYPE, "person": person,
        "property": listing["property"], "message": "Signed in at " + listing["property"]["street"]})
    # 204 means the account has archived this lead source, so nothing was created.
    if status == 204:
        return "ignored"
    if visit.get("consent") != "yes":
        return "saved, no follow up asked"
    _, body = client.call("GET", "/people", {"email": email})
    people = body.get("people") or []
    if not people:
        raise RuntimeError("Follow Up Boss took the event but no person has this email")
    person_id = people[0]["id"]
    if on_plan(client, person_id, listing["action_plan_id"]):
        return "already on the plan"
    client.call("POST", "/actionPlansPeople", body={"personId": person_id, "actionPlanId": listing["action_plan_id"]})
    return "plan started"


def form_url(base_url, listing_id):
    return base_url.rstrip("/") + "/signin?" + urllib.parse.urlencode({"listing": listing_id})


def write_codes(listings, base_url, folder):
    import segno

    folder = pathlib.Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    written = []
    for listing in listings:
        path = folder / (listing["id"] + ".png")
        segno.make(form_url(base_url, listing["id"]), error="m").save(str(path), scale=10, border=4)
        written.append(path)
    return written


HEAD = """<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Sign in</title><style>
body{font:17px/1.45 system-ui,sans-serif;max-width:26rem;margin:0 auto;padding:1.25rem;color:#1c2430;background:#fff}
h1{font-size:1.4rem;margin:.2rem 0 1rem}label{display:block;margin:.7rem 0}
input[name]:not([type=checkbox]){display:block;box-sizing:border-box;width:100%;padding:.6rem;font:inherit;border:1px solid #8a94a3;border-radius:6px}
.tick{display:flex;gap:.6rem;align-items:flex-start}.tick input{width:1.3rem;height:1.3rem;flex:none}
button{width:100%;padding:.75rem;font:inherit;font-weight:600;color:#fff;background:#14532d;border:0;border-radius:6px;margin-top:.6rem}
</style>
"""

PAGE = """<h1>%s</h1>
<form method="post">
<p><label>First name <input name="first_name" required></label></p>
<p><label>Last name <input name="last_name"></label></p>
<p><label>Email <input name="email" type="email" required></label></p>
<p><label>Phone <input name="phone" type="tel"></label></p>
<p><label class="tick"><input name="consent" type="checkbox" value="yes"> Send me follow ups by email and text</label></p>
<button>Sign in</button></form>"""


def make_server(client, listings, port=0):
    by_id = {listing["id"]: listing for listing in listings}

    class Handler(BaseHTTPRequestHandler):
        def listing(self):
            parts = urllib.parse.urlsplit(self.path)
            wanted = urllib.parse.parse_qs(parts.query).get("listing", [""])[0]
            return by_id.get(wanted) if parts.path == "/signin" else None

        def reply(self, status, text):
            body = (HEAD + text).encode()
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            listing = self.listing()
            if not listing:
                return self.reply(404, "Unknown listing")
            self.reply(200, PAGE % html.escape(listing["property"]["street"]))

        def do_POST(self):
            listing = self.listing()
            if not listing:
                return self.reply(404, "Unknown listing")
            length = int(self.headers.get("Content-Length", 0))
            if not 0 < length <= MAX_BODY:
                return self.reply(400, "Bad form")
            form = urllib.parse.parse_qs(self.rfile.read(length).decode())
            try:
                sign_in(client, {key: values[0] for key, values in form.items()}, listing)
            except ValueError as error:
                return self.reply(400, html.escape(str(error)))
            except (OSError, RuntimeError) as error:
                print("sign-in failed: %s" % error, file=sys.stderr)
                return self.reply(502, "That did not save. Please tell the agent.")
            self.reply(200, "Thanks, you are signed in.")

        def log_message(self, *args):
            pass

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["qr", "serve"])
    parser.add_argument("listings")
    parser.add_argument("--base-url", default="http://127.0.0.1:8800")
    parser.add_argument("--out", default="qr")
    parser.add_argument("--port", type=int, default=8800)
    args = parser.parse_args(argv)
    listings = json.loads(pathlib.Path(args.listings).read_text(encoding="utf-8"))
    if args.command == "qr":
        for path in write_codes(listings, args.base_url, args.out):
            print(path)
        return 0
    key = os.environ.get("FUB_API_KEY")
    if not key:
        print("Set FUB_API_KEY first.", file=sys.stderr)
        return 2
    client = Client(key, os.environ.get("FUB_BASE_URL", BASE_URL), system_key=os.environ.get("FUB_SYSTEM_KEY"),
                    system=os.environ.get("FUB_SYSTEM") or "open-house-signin")
    make_server(client, listings, args.port).serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
