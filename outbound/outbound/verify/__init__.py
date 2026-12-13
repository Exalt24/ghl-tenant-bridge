"""Verification vendors behind one interface. `make_verifier` builds a client from a vendor name and the environment variable that holds its key."""

from __future__ import annotations

from typing import Any

from ..http import ConfigError
from .base import VERDICTS, BatchOutcome, Verdict, Verifier, verify_many
from .millionverifier import MillionVerifier
from .neverbounce import NeverBounce
from .zerobounce import ZeroBounce

VENDORS = {"millionverifier": MillionVerifier, "neverbounce": NeverBounce, "zerobounce": ZeroBounce}

__all__ = ["VERDICTS", "VENDORS", "BatchOutcome", "Verdict", "Verifier", "make_verifier", "verify_many"]


def make_verifier(vendor: str, key_env: str, *, base_url: str | None = None, env: dict[str, str] | None = None, **kw: Any) -> Verifier:
    cls = VENDORS.get(vendor)
    if cls is None:
        raise ConfigError(f"unknown verification vendor {vendor!r}, use one of {', '.join(sorted(VENDORS))}")
    args: dict[str, Any] = {"env": env, **kw}
    if base_url:
        args["base_url"] = base_url
    return cls.from_env(key_env, **args)
