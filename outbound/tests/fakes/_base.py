"""Shared machinery for the stand-in servers: a real HTTP server on a free port, a script of per request modes, and a record of what arrived.

A stand-in is a hand written reading of the vendor's pages (contracts/<vendor>/SOURCE.md says which page for each rule). Where it is stricter than the
vendor on purpose, the rule has a name in `self.rules`, so a mutant can switch it off and the suite must notice.
"""

from __future__ import annotations

import json
import threading
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlsplit


class FakeClock:
    """Time that only moves when something sleeps, so a rate limit test needs no real waiting."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


class Reply:
    def __init__(self, status: int = 200, body: Any = None, headers: dict[str, str] | None = None, raw: bytes | None = None) -> None:
        self.status = status
        self.headers = headers or {}
        self.raw = raw if raw is not None else json.dumps(body).encode("utf-8")


class FakeVendor:
    rules: set[str] = set()
    default_mode = "ok"

    def __init__(self) -> None:
        self.script: deque[str] = deque()
        self.requests: list[dict[str, Any]] = []
        self.effects = 0
        self.lock = threading.Lock()
        self.mode = self.default_mode
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.clock: FakeClock | None = None

    # ---- lifecycle -----------------------------------------------------------------------------------------------------------
    def start(self) -> "FakeVendor":
        fake = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args: Any) -> None:  # silence the default stderr log
                return

            def _serve(self) -> None:
                parts = urlsplit(self.path)
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b""
                query = parse_qs(parts.query, keep_blank_values=True)
                headers = {k.lower(): v for k, v in self.headers.items()}
                try:
                    parsed = json.loads(raw) if raw else None
                except ValueError:
                    parsed = None
                mode = fake.next_mode()
                reply = fake.respond(self.command, parts.path, query, headers, parsed, mode)
                with fake.lock:
                    fake.requests.append({"method": self.command, "path": parts.path, "query": query, "headers": headers, "json": parsed, "mode": mode, "status": reply.status})
                self.send_response(reply.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(reply.raw)))
                for k, v in reply.headers.items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(reply.raw)

            do_GET = do_POST = do_PUT = do_DELETE = _serve

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    @property
    def base(self) -> str:
        assert self._server is not None
        return f"http://127.0.0.1:{self._server.server_port}"

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
        if self._thread is not None:
            self._thread.join(timeout=5)

    def reset(self) -> None:
        with self.lock:
            self.script.clear()
            self.requests.clear()
            self.effects = 0
            self.mode = self.default_mode
            self.clock = None
        self.reset_state()

    def reset_state(self) -> None:
        """Forget the world the test built (overridden by each stand-in)."""

    # ---- scripting ---------------------------------------------------------------------------------------------------------------
    def next_mode(self) -> str:
        with self.lock:
            return self.script.popleft() if self.script else self.mode

    def queue(self, *modes: str) -> None:
        with self.lock:
            self.script.extend(modes)

    def respond(self, method: str, path: str, query: dict[str, list[str]], headers: dict[str, str], body: Any, mode: str) -> Reply:
        raise NotImplementedError

    def calls(self, path: str | None = None) -> list[dict[str, Any]]:
        with self.lock:
            return [r for r in self.requests if path is None or r["path"] == path]
