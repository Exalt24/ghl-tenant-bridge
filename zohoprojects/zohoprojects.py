"""Zoho Projects: log time against a task and report logged hours and cost against the approved hours.

Written from Zoho's API documentation (tasks list in the REST API, time log add in V3, OAuth refresh token) and
checked against a stand-in server. Standard library only.
"""

from __future__ import annotations

import json
import sys
import urllib.error
import urllib.parse
import urllib.request

PAGE = 100
WARN_AT = 0.8


class ZohoError(Exception):
    pass


class ZohoProjects:
    def __init__(self, portal: str, client_id: str, client_secret: str, refresh_token: str,
                 api: str = "https://projectsapi.zoho.com", accounts: str = "https://accounts.zoho.com"):
        self.portal = portal
        self.api = api.rstrip("/")
        self.accounts = accounts.rstrip("/")
        self._grant = {"grant_type": "refresh_token", "client_id": client_id,
                       "client_secret": client_secret, "refresh_token": refresh_token}
        self._token = ""

    def _open(self, request: urllib.request.Request) -> dict:
        with urllib.request.urlopen(request, timeout=30) as response:
            body = response.read()
        return json.loads(body) if body.strip() else {}

    def _refresh(self) -> None:
        data = urllib.parse.urlencode(self._grant).encode()
        reply = self._open(urllib.request.Request(f"{self.accounts}/oauth/v2/token", data=data))
        if "access_token" not in reply:  # Zoho answers 200 with {"error": ...} for a bad grant
            raise ZohoError(f"token refused: {reply.get('error', 'no access token in the reply')}")
        self._token = reply["access_token"]

    def _call(self, path: str, body: dict | None = None) -> dict:
        if not self._token:
            self._refresh()
        for attempt in (1, 2):
            headers = {"Authorization": f"Zoho-oauthtoken {self._token}"}
            data = None
            if body is not None:
                headers["Content-Type"] = "application/json"
                data = json.dumps(body).encode()
            try:
                return self._open(urllib.request.Request(self.api + path, data=data, headers=headers))
            except urllib.error.HTTPError as exc:
                if exc.code == 401 and attempt == 1:  # access tokens last an hour
                    self._refresh()
                    continue
                raise ZohoError(f"{exc.code} on {path}") from exc
        raise ZohoError(f"no answer for {path}")

    def tasks(self, project: str) -> list[dict]:
        found: list[dict] = []
        index = 1
        while True:
            page = self._call(f"/restapi/portal/{self.portal}/projects/{project}/tasks/?index={index}&range={PAGE}").get("tasks", [])
            found += page
            if len(page) < PAGE:
                return found
            index += PAGE

    def log_time(self, project: str, task: str, day: str, hours: str, notes: str, billable: bool = True) -> dict:
        """day is YYYY-MM-DD, hours is HH.MM as the V3 reference shows it."""
        return self._call(f"/api/v3/portal/{self.portal}/projects/{project}/log", {
            "log_name": notes[:100], "date": day, "hours": hours, "notes": notes,
            "bill_status": "Billable" if billable else "Non Billable",
            "module": {"id": task, "type": "task"},
        })


def budget_report(tasks: list[dict], approved: dict[str, float], rate: float) -> list[dict]:
    """One row per task list: hours logged, hours approved, cost, and whether to ask before going on."""
    logged: dict[str, float] = {}
    for task in tasks:
        name = (task.get("tasklist") or {}).get("name", "No task list")
        hours = task.get("log_hours") or {}
        logged[name] = logged.get(name, 0.0) + float(hours.get("billable_hours", 0)) + float(hours.get("non_billable_hours", 0))

    rows = []
    for name in sorted(set(logged) | set(approved)):
        used, limit = round(logged.get(name, 0.0), 2), approved.get(name)
        if limit is None:
            state = "no approval on file" if used else "not started"
        elif used > limit:
            state = "over budget"
        elif used >= limit * WARN_AT:
            state = "ask before going on"
        else:
            state = "within budget"
        rows.append({"tasklist": name, "logged": used, "approved": limit, "cost": round(used * rate, 2), "state": state})
    return rows


def main(argv: list[str]) -> int:
    with open(argv[1], encoding="utf-8") as handle:
        config = json.load(handle)
    client = ZohoProjects(**config["zoho"])
    for row in budget_report(client.tasks(config["project"]), config["approved_hours"], config["hourly_rate"]):
        limit = "-" if row["approved"] is None else row["approved"]
        print(f"{row['tasklist']:<28} {row['logged']:>7} of {limit!s:<6} ${row['cost']:>9.2f}  {row['state']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
