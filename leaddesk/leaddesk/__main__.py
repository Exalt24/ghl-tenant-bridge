"""The desk from a terminal. DATABASE_URL names the Postgres.

    python -m leaddesk init                      create the schema
    python -m leaddesk import prospects.csv      load a file
    python -m leaddesk import-highlevel          load the HighLevel sub-account (HIGHLEVEL_TOKEN, HIGHLEVEL_LOCATION_ID)
    python -m leaddesk due                       callbacks due now
    python -m leaddesk serve --port 8000         the screen and the API (LEADDESK_PASSWORD)
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import sys
from datetime import datetime, timezone

from . import desk, highlevel


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m leaddesk", description="The lead desk.")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init")
    load = sub.add_parser("import")
    load.add_argument("file", type=pathlib.Path)
    sub.add_parser("import-highlevel")
    sub.add_parser("due")
    serve = sub.add_parser("serve")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8000")))
    args = parser.parse_args(argv)
    url = os.environ.get("DATABASE_URL")
    if not url:
        print("DATABASE_URL is not set", file=sys.stderr)
        return 2
    region = os.environ.get("LEADDESK_REGION", "PH")
    try:
        if args.command == "serve":
            import uvicorn

            from .web import create_app

            uvicorn.run(create_app(), host=args.host, port=args.port)
            return 0
        if args.command == "init":
            print("schema created" if desk.init_schema(url) else "schema already there")
            return 0
        conn = desk.connect(url)
        with conn:
            if args.command == "import":
                out = desk.import_csv(conn, args.file.read_text(encoding="utf-8-sig"), args.file.name, region)
            elif args.command == "import-highlevel":
                token, location = os.environ.get("HIGHLEVEL_TOKEN"), os.environ.get("HIGHLEVEL_LOCATION_ID")
                if not (token and location):
                    print("HIGHLEVEL_TOKEN and HIGHLEVEL_LOCATION_ID are not set", file=sys.stderr)
                    return 2
                out = highlevel.import_contacts(conn, token, location, region)
            else:
                out = desk.due_callbacks(conn, datetime.now(timezone.utc))
        print(json.dumps(out, indent=2, default=str))
        return 0
    except (desk.DeskError, OSError, RuntimeError) as exc:
        print("error: %s" % exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
