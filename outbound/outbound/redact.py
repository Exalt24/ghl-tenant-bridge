"""Keep a credential out of every log line.

A key is registered the moment it is read from the environment. `mask` replaces each registered value (longest first) and
the common query and header shapes, and `install` puts the same mask on the root logger so a record that carries a key in
its message, its arguments or its exception text is cleaned before any handler sees it.
"""

from __future__ import annotations

import logging
import re

MASK = "***"
_MIN_SECRET_LEN = 6
_secrets: set[str] = set()
_QUERY = re.compile(r"((?:api|api_key|apikey|key|access_token|token)=)[^&\s\"']+", re.IGNORECASE)
_BEARER = re.compile(r"(Bearer\s+)[A-Za-z0-9._~+/=-]+", re.IGNORECASE)


def register(*values: str | None) -> None:
    for value in values:
        if isinstance(value, str) and len(value) >= _MIN_SECRET_LEN:
            _secrets.add(value)


def forget_all() -> None:
    _secrets.clear()


def mask(text: str) -> str:
    for secret in sorted(_secrets, key=len, reverse=True):
        text = text.replace(secret, MASK)
    text = _QUERY.sub(lambda m: m.group(1) + MASK, text)
    return _BEARER.sub(lambda m: m.group(1) + MASK, text)


class _MaskFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = mask(record.getMessage())
        record.args = None
        if record.exc_info:
            record.exc_text = mask(logging.Formatter().formatException(record.exc_info))
            record.exc_info = None
        return True


def install() -> None:
    root = logging.getLogger()
    if not any(isinstance(f, _MaskFilter) for f in root.filters):
        root.addFilter(_MaskFilter())
    for handler in root.handlers:
        if not any(isinstance(f, _MaskFilter) for f in handler.filters):
            handler.addFilter(_MaskFilter())
