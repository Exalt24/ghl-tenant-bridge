"""One interface over three verification vendors.

Every vendor has its own result words, so each client maps them onto four verdicts:

    valid     safe to send to
    invalid   do not send: the mailbox does not exist, or the address is a trap, a complainer or a throwaway
    risky     deliverable but with a known problem (a catch all domain, a role address, a full mailbox): send only in a small separate segment
    unknown   the vendor could not tell: retry later, never treat as valid

The mapping tables live in each vendor module and `docs/cold-email-ops.md` prints them; a test fails when the two disagree.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Protocol

from .. import redact
from ..http import ConfigError, VendorError

VERDICTS = ("valid", "invalid", "risky", "unknown")
# Single address calls are for a form or a handful of addresses. All three vendors tell you to send a whole list through their bulk file
# API instead (NeverBounce says an account can be locked for single calls over a list), and that bulk path is not built here.
DEFAULT_SINGLE_CALL_CAP = 200


@dataclass(frozen=True)
class Verdict:
    email: str
    verdict: str
    vendor: str
    vendor_result: str
    vendor_sub: str | None = None
    flags: tuple[str, ...] = ()
    suggestion: str | None = None
    mapped: bool = True  # False when the vendor sent a word this client has no row for; the verdict is then `unknown`

    def __post_init__(self) -> None:
        if self.verdict not in VERDICTS:
            raise ValueError(f"verdict must be one of {VERDICTS}")


class Verifier(Protocol):
    vendor: str

    def verify(self, email: str) -> Verdict: ...

    def credits(self) -> int | None: ...


@dataclass
class BatchOutcome:
    verdicts: list[Verdict] = field(default_factory=list)
    errors: list[tuple[str, str]] = field(default_factory=list)  # (email, error kind)

    def counts(self) -> dict[str, int]:
        out = {v: 0 for v in VERDICTS}
        for v in self.verdicts:
            out[v.verdict] += 1
        return out


def read_key(env: dict[str, str] | None, name: str, what: str) -> str:
    """The key comes from the environment variable named in the config and from nowhere else. It is registered for log masking at once."""
    source = os.environ if env is None else env
    value = (source.get(name) or "").strip()
    if not value:
        raise ConfigError(f"{what}: the environment variable {name} is not set")
    redact.register(value)
    return value


def verify_many(verifier: Verifier, addresses: list[str], *, single_call_cap: int = DEFAULT_SINGLE_CALL_CAP) -> BatchOutcome:
    """Verify a short list one address at a time. A list over the cap is refused, not truncated: it belongs in the vendor's bulk API."""
    if len(addresses) > single_call_cap:
        raise ConfigError(
            f"{len(addresses)} addresses is over the single call cap of {single_call_cap}: {verifier.vendor} wants a list this size sent through its bulk file API"
        )
    out = BatchOutcome()
    for address in addresses:
        try:
            out.verdicts.append(verifier.verify(address))
        except VendorError as exc:
            if exc.kind in ("auth", "credits"):
                raise  # every later call would fail the same way and spend retries
            out.errors.append((address, exc.kind))
    return out
