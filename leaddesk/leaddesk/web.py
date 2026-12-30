"""The desk's screen and its small API, served by FastAPI.

    DATABASE_URL=postgresql://... LEADDESK_PASSWORD=... python -m leaddesk serve

Every page and call needs HTTP Basic with that password (any user name); /healthz does not. A form posted from another
site is refused by its Origin header. HIGHLEVEL_TOKEN and HIGHLEVEL_LOCATION_ID turn on the HighLevel import.
"""
from __future__ import annotations

import base64
import binascii
import hmac
import html
import os
import urllib.parse
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Callable, Mapping

from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel

from . import desk, highlevel

MAX_UPLOAD = 2_000_000
CSS = """body{font:15px system-ui,sans-serif;max-width:860px;margin:0 auto;padding:12px;color:#1a1a1a}
table{border-collapse:collapse;width:100%}td,th{border-bottom:1px solid #ddd;padding:5px 6px;text-align:left;vertical-align:top}
form.inline{display:inline}input,select,button{font:inherit;padding:5px;max-width:100%}.msg{background:#eef6ee;padding:8px}
.err{background:#fdecec;padding:8px}nav a{margin-right:12px}
@media(max-width:600px){table,tbody,tr,td{display:block}th{display:none}tr{border-bottom:1px solid #ddd;padding:6px 0}td{border:0;padding:1px 0}}"""


class Recording(BaseModel):
    caller_phone: str
    recording_ref: str
    started_at: datetime
    duration_s: int


def e(value: object) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def _page(title: str, body: str, request: Request) -> HTMLResponse:
    note = ""
    for key, css in (("msg", "msg"), ("err", "err")):
        if request.query_params.get(key):
            note += f'<p class="{css}">{e(request.query_params[key][:300])}</p>'
    return HTMLResponse(f'<!doctype html><html lang="en"><head><meta charset="utf-8">'
                        f'<meta name="viewport" content="width=device-width,initial-scale=1"><title>{e(title)}</title>'
                        f'<style>{CSS}</style></head><body><nav><a href="/">Desk</a></nav><h1>{e(title)}</h1>{note}{body}</body></html>')


def _back(path: str, **note: str) -> RedirectResponse:
    query = urllib.parse.urlencode(note)
    return RedirectResponse(path + ("?" + query if query else ""), status_code=303)


def _people(rows: list[dict]) -> str:
    if not rows:
        return "<p>Nobody.</p>"
    out = []
    for r in rows:
        who = e(r["name"] or r["email"] or r["phone"])
        if r["kind"] == "lead":
            who = f'<a href="/leads/{r["id"]}">{who}</a>'
            action = e(r["state"])
        else:
            action = (f'<form class="inline" method="post" action="/prospects/{r["id"]}/convert">'
                      f'<button>Make a lead</button></form>')
        out.append(f'<tr><td>{who}</td><td>{e(r["company"])}</td><td>{e(r["phone"])}<br>{e(r["email"])}</td><td>{action}</td></tr>')
    return "<table><tr><th>Name</th><th>Company</th><th>Reach</th><th>Stage</th></tr>" + "".join(out) + "</table>"


def create_app(env: Mapping[str, str] | None = None, *, fetch: Callable[[str, str], dict] | None = None) -> FastAPI:
    env = os.environ if env is None else env
    url = env.get("DATABASE_URL") or ""
    password = env.get("LEADDESK_PASSWORD") or ""
    if not url:
        raise RuntimeError("DATABASE_URL is not set")
    if not password:
        raise RuntimeError("LEADDESK_PASSWORD is not set; the desk is not served without one")
    region = env.get("LEADDESK_REGION", "PH")
    crm = (env.get("HIGHLEVEL_TOKEN"), env.get("HIGHLEVEL_LOCATION_ID"))
    desk.init_schema(url)
    app = FastAPI(title="Lead desk", docs_url=None, redoc_url=None, openapi_url=None)

    @contextmanager
    def database():
        conn = desk.connect(url)
        try:
            yield conn
        finally:
            conn.close()

    @app.middleware("http")
    async def guard(request: Request, call_next):
        if request.url.path == "/healthz":
            return await call_next(request)
        kind, _, value = (request.headers.get("authorization") or "").partition(" ")
        given = ""
        if kind.lower() == "basic":
            try:
                given = base64.b64decode(value, validate=True).decode("utf-8").partition(":")[2]
            except (binascii.Error, UnicodeDecodeError):
                given = ""
        if not hmac.compare_digest(given.encode(), password.encode()):
            return JSONResponse({"error": "sign in"}, status_code=401, headers={"WWW-Authenticate": 'Basic realm="Lead desk"'})
        origin = request.headers.get("origin")
        if request.method == "POST" and origin and urllib.parse.urlsplit(origin).netloc != request.headers.get("host"):
            return JSONResponse({"error": "that form came from another site"}, status_code=403)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Frame-Options"] = "DENY"
        return response

    @app.exception_handler(desk.DeskError)
    async def refused(request: Request, exc: desk.DeskError):
        if request.url.path.startswith("/api/"):
            return JSONResponse({"error": str(exc)}, status_code=422)
        here = urllib.parse.urlsplit(request.headers.get("referer") or "/").path or "/"
        return _back(here, err=str(exc))

    @app.get("/healthz")
    def healthz():
        with database() as conn:
            conn.execute("select 1")
        return {"ok": True}

    @app.get("/")
    def home(request: Request, q: str = ""):
        with database() as conn:
            counts = desk.pipeline_counts(conn)
            due = desk.due_callbacks(conn, datetime.now(timezone.utc))
            people = desk.search(conn, q, region) if q.strip() else desk.recent(conn)
            team = desk.agents(conn)
        body = "<p>" + " · ".join(f"{s} <b>{counts[s]}</b>" for s in desk.STAGES) + "</p><h2>Callbacks due</h2>"
        body += "".join(
            f'<p><a href="/leads/{c["lead_id"]}">{e(c["name"])}</a> {e(c["due_at"].isoformat(timespec="minutes"))} {e(c["reason"])} '
            f'<form class="inline" method="post" action="/callbacks/{c["id"]}/done"><button>Done</button></form></p>'
            for c in due) or "<p>None due.</p>"
        body += (f'<h2>{"Found" if q.strip() else "Newest"}</h2><form method="get" action="/"><input name="q" value="{e(q)}" '
                 'placeholder="name, company, email or last 4 digits"> <button>Search</button></form>') + _people(people)
        body += ('<h2>Import a CSV</h2><form method="post" action="/import" enctype="multipart/form-data">'
                 '<input type="file" name="file" accept=".csv,text/csv" required> <button>Import</button></form>')
        if all(crm):
            body += '<form method="post" action="/import/highlevel"><p><button>Import contacts from HighLevel</button></p></form>'
        body += ("<h2>Team</h2><p>" + (", ".join(e(a["name"]) for a in team) or "No agents yet.") + "</p>"
                 '<form method="post" action="/agents"><input name="name" placeholder="agent name" required> <button>Add agent</button></form>')
        return _page("Lead desk", body, request)

    def _summary(counts: dict) -> str:
        return ("{total} rows: {created} new, {duplicate_in_file} repeated in the file, {duplicate_existing} already on the desk, "
                "{invalid} with no usable phone or email").format(**counts)

    @app.post("/import")
    def upload(file: UploadFile = File(...)):
        data = file.file.read(MAX_UPLOAD + 1)
        if len(data) > MAX_UPLOAD:
            raise desk.DeskError("the file is over 2 MB")
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise desk.DeskError("the file is not UTF-8 text") from None
        with database() as conn:
            counts = desk.import_csv(conn, text, (file.filename or "upload")[:100], region)
        return _back("/", msg=_summary(counts))

    @app.post("/import/highlevel")
    def from_highlevel():
        if not all(crm):
            raise desk.DeskError("HighLevel is not configured")
        with database() as conn:
            counts = highlevel.import_contacts(conn, crm[0], crm[1], region, **({"get": fetch} if fetch else {}))
        return _back("/", msg="HighLevel: " + _summary(counts))

    @app.post("/agents")
    def new_agent(name: str = Form("")):
        with database() as conn:
            desk.add_agent(conn, name[:80])
        return _back("/", msg="Agent added")

    @app.post("/prospects/{prospect_id}/convert")
    def make_lead(prospect_id: int):
        with database() as conn:
            lead_id, created = desk.convert(conn, prospect_id)
            linked = desk.rematch_recordings(conn)
        extra = f", {linked} recording(s) linked" if linked else ""
        return _back(f"/leads/{lead_id}", msg=("Lead made" if created else "Already a lead") + extra)

    @app.get("/leads/{lead_id}")
    def lead_page(request: Request, lead_id: int):
        with database() as conn:
            lead = desk.lead_detail(conn, lead_id)
            team = desk.agents(conn)
        options = "".join(f'<option value="{a["id"]}">{e(a["name"])}</option>' for a in team)
        steps = sorted(desk.NEXT_STAGES[lead["stage"]], key=desk.STAGES.index)  # forward first, never "lost" by default
        base = f"/leads/{lead_id}"
        body = (f'<p>{e(lead["company"])}<br>{e(lead["phone"])} {e(lead["email"])}<br>Stage <b>{e(lead["stage"])}</b>, '
                f'owner {e(lead["owner"] or "nobody")}, from {e(lead["source"])}</p>')
        if steps:
            body += (f'<form method="post" action="{base}/stage"><select name="stage">' +
                     "".join(f"<option>{s}</option>" for s in steps) + "</select> <button>Move stage</button></form>")
        body += f'<form method="post" action="{base}/assign"><p><select name="agent_id">{options}</select> <button>Assign</button></p></form>'
        cb = lead["callback"]
        body += "<h2>Callback</h2>" + (f"<p>{e(cb[1].isoformat(timespec='minutes'))} {e(cb[2])}</p>" if cb else "<p>None set.</p>")
        if lead["stage"] not in ("won", "lost"):
            body += (f'<form method="post" action="{base}/callback">in <input type="number" name="hours" min="0" max="2000" '
                     'value="24" style="width:6em"> hours <input name="reason" placeholder="reason" maxlength="200"> <button>Set</button></form>')
        body += (f'<h2>Notes</h2><form method="post" action="{base}/note"><select name="author_id">{options}</select> '
                 '<input name="body" placeholder="note" maxlength="2000" required> <button>Add</button></form>')
        body += "".join(f"<p><b>{e(who)}</b> {e(at.isoformat(timespec='minutes'))}<br>{e(text)}</p>" for at, who, text in lead["notes"])
        body += "<h2>Call recordings</h2>" + ("".join(
            f"<p>{e(r['started_at'].isoformat(timespec='minutes'))}, {r['duration_s']} s, {e(r['recording_ref'])}</p>"
            for r in lead["recordings"]) or "<p>None.</p>")
        body += "<h2>History</h2>" + "".join(f"<p>{e(at.isoformat(timespec='minutes'))} {e(kind)}</p>" for at, kind, _ in lead["events"])
        return _page(lead["name"] or lead["email"] or lead["phone"] or "Lead", body, request)

    @app.post("/leads/{lead_id}/stage")
    def stage(lead_id: int, stage: str = Form(...)):
        with database() as conn:
            desk.set_stage(conn, lead_id, stage)
        return _back(f"/leads/{lead_id}", msg="Stage moved")

    @app.post("/leads/{lead_id}/assign")
    def give(lead_id: int, agent_id: int = Form(...)):
        with database() as conn:
            desk.assign(conn, lead_id, agent_id)
        return _back(f"/leads/{lead_id}", msg="Assigned")

    @app.post("/leads/{lead_id}/note")
    def note(lead_id: int, author_id: int = Form(...), body: str = Form("")):
        with database() as conn:
            desk.add_note(conn, lead_id, author_id, body[:2000])
        return _back(f"/leads/{lead_id}", msg="Note added")

    @app.post("/leads/{lead_id}/callback")
    def call_back(lead_id: int, hours: int = Form(...), reason: str = Form("")):
        if not 0 <= hours <= 2000:
            raise desk.DeskError("a callback is 0 to 2000 hours ahead")
        with database() as conn:
            desk.schedule_callback(conn, lead_id, datetime.now(timezone.utc) + timedelta(hours=hours), reason=reason[:200])
        return _back(f"/leads/{lead_id}", msg="Callback set")

    @app.post("/callbacks/{callback_id}/done")
    def done(callback_id: int):
        with database() as conn:
            desk.complete_callback(conn, callback_id, datetime.now(timezone.utc))
        return _back("/", msg="Callback closed")

    @app.post("/api/recordings")
    def recording(item: Recording):
        with database() as conn:
            return desk.attach_recording(conn, item.caller_phone, item.recording_ref, item.started_at, item.duration_s, region)

    @app.get("/api/due")
    def due_now():
        with database() as conn:
            rows = desk.due_callbacks(conn, datetime.now(timezone.utc))
        return [{**r, "due_at": r["due_at"].isoformat()} for r in rows]

    return app
