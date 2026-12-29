"""Read one HighLevel sub-account through API v2. GET only: this module has no way to write.

Paths, headers and pagination fields are the ones a developer sandbox answered with on
2026-12-30. Opportunity custom fields came back as [{"id", "fieldValue"}] on the single record
read, so a record whose search row carries none is read once by id before its kW is judged.
"""
import json
import time
import urllib.error
import urllib.parse
import urllib.request

BASE = "https://services.leadconnectorhq.com"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")
# HighLevel serves conversations on an older version header than the rest.
VERSION, CONVERSATIONS_VERSION = "2021-07-28", "2021-04-15"
PAGE = 100


class GhlError(Exception):
    def __init__(self, status, path, message):
        super().__init__(f"HTTP {status} on {path.split('?')[0]}: {message}")
        self.status = status


class Client:
    def __init__(self, token, location_id, base=BASE, gap=0.45, sleep=time.sleep, retries=4):
        self._token, self.location, self.base = token, location_id, base.rstrip("/")
        self.gap, self.sleep, self.retries = gap, sleep, retries

    def get(self, path, params=None, version=VERSION):
        url = self.base + path + ("?" + urllib.parse.urlencode(params) if params else "")
        request = urllib.request.Request(url, method="GET", headers={
            "Authorization": "Bearer " + self._token, "Version": version,
            "Accept": "application/json", "User-Agent": UA})
        for attempt in range(self.retries + 1):
            self.sleep(self.gap)
            try:
                with urllib.request.urlopen(request, timeout=30) as response:
                    return json.loads(response.read().decode() or "{}")
            except urllib.error.HTTPError as error:
                if error.code in (429, 500, 502, 503, 504) and attempt < self.retries:
                    self.sleep(2 ** attempt)
                    continue
                raise GhlError(error.code, path, error.read().decode(errors="replace")[:200]) from None

    def _pages(self, path, params, key):
        """Follow meta.startAfter and meta.startAfterId until a page stops short. A repeated cursor
        ends the loop, so a server that never advances cannot hang a morning run."""
        params = dict(params, limit=PAGE)
        seen_ids, cursors = set(), set()
        while True:
            body = self.get(path, params)
            rows = body.get(key) or []
            for row in rows:
                if row["id"] not in seen_ids:
                    seen_ids.add(row["id"])
                    yield row
            meta = body.get("meta") or {}
            cursor = (meta.get("startAfter"), meta.get("startAfterId"))
            if len(rows) < PAGE or not cursor[1] or cursor in cursors:
                return
            cursors.add(cursor)
            params.update(startAfter=cursor[0], startAfterId=cursor[1])

    def users(self):
        return self.get("/users/", {"locationId": self.location}).get("users") or []

    def pipelines(self):
        return self.get("/opportunities/pipelines", {"locationId": self.location}).get("pipelines") or []

    def contacts(self):
        return list(self._pages("/contacts/", {"locationId": self.location}, "contacts"))

    def opportunities(self):
        return list(self._pages("/opportunities/search", {"location_id": self.location}, "opportunities"))

    def opportunity(self, opportunity_id):
        body = self.get(f"/opportunities/{urllib.parse.quote(opportunity_id)}")
        return body.get("opportunity") or body

    def tasks(self, contact_id):
        return self.get(f"/contacts/{urllib.parse.quote(contact_id)}/tasks").get("tasks") or []

    def messages(self, contact_id):
        found = self.get("/conversations/search", {"locationId": self.location, "contactId": contact_id},
                         CONVERSATIONS_VERSION).get("conversations") or []
        rows = []
        for conversation in found:
            params = {"limit": PAGE}
            last = None
            while True:
                body = self.get(f"/conversations/{conversation['id']}/messages", params, CONVERSATIONS_VERSION)
                page = body.get("messages") or {}
                rows.extend(page.get("messages") or [])
                following = page.get("lastMessageId")
                if not page.get("nextPage") or not following or following == last:
                    break
                last = params["lastMessageId"] = following
        return rows

    def pull(self, needs_detail=lambda o: o.get("status") == "won" and not o.get("customFields")):
        data = {"users": self.users(), "pipelines": self.pipelines(), "contacts": self.contacts(),
                "opportunities": self.opportunities(), "tasks": [], "messages": []}
        data["opportunities"] = [dict(o, customFields=self.opportunity(o["id"]).get("customFields") or [])
                                 if needs_detail(o) else o for o in data["opportunities"]]
        for contact in data["contacts"]:
            data["tasks"].extend(dict(t, contactId=contact["id"]) for t in self.tasks(contact["id"]))
            data["messages"].extend(dict(m, contactId=contact["id"]) for m in self.messages(contact["id"]))
        return data
