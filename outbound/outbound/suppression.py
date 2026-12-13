"""The suppression list: addresses and domains that must never be emailed again.

One entry per line in a text file. `jane@acme.com` suppresses that mailbox under every spelling (`Jane+promo@Acme.com` too, through the
same key the cleaner dedupes on); `@acme.com` suppresses a whole domain; a line starting with `#` is a comment. Reply triage writes an
unsubscribe here and the list cleaner reads it, so one file is the single memory of who said no.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

from . import emails


class Suppression:
    def __init__(self, entries: list[str] | None = None, *, strip_plus: bool = True) -> None:
        self.strip_plus = strip_plus
        self._addresses: set[str] = set()
        self._domains: set[str] = set()
        for entry in entries or []:
            self.add(entry)

    def _parse(self, value: str) -> tuple[str, str] | None:
        text = emails.normalise(value)
        if text.startswith("@"):
            domain = text[1:]
            return ("domain", domain) if domain and emails.syntax_problem("x@" + domain) is None else None
        if emails.syntax_problem(text) is not None:
            return None
        return ("address", emails.dedupe_key(text, strip_plus=self.strip_plus))

    def add(self, value: str) -> bool:
        """True when this made the list longer, False when it was already there or is not an address or a `@domain`."""
        parsed = self._parse(value)
        if parsed is None:
            return False
        kind, key = parsed
        bucket = self._addresses if kind == "address" else self._domains
        if key in bucket:
            return False
        bucket.add(key)
        return True

    def matches(self, address: str) -> str | None:
        """`address`, `domain` or None for an already normalised address."""
        if emails.dedupe_key(address, strip_plus=self.strip_plus) in self._addresses:
            return "address"
        _, domain = emails.split_address(address)
        return "domain" if domain in self._domains else None

    def __len__(self) -> int:
        return len(self._addresses) + len(self._domains)

    def entries(self) -> list[str]:
        return sorted(self._addresses) + sorted("@" + d for d in self._domains)

    @classmethod
    def load(cls, path: str | os.PathLike[str], *, strip_plus: bool = True) -> "Suppression":
        sup = cls(strip_plus=strip_plus)
        p = Path(path)
        if p.exists():
            for line in p.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line and not line.startswith("#"):
                    sup.add(line)
        return sup

    def save(self, path: str | os.PathLike[str]) -> None:
        """Write the whole list through a temp file and a rename, so a crash never leaves half a list."""
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(p.parent), prefix=p.name + ".", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
                fh.write("".join(e + "\n" for e in self.entries()))
            os.replace(tmp, p)
        except BaseException:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise
