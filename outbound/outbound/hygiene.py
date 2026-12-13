"""Lead list hygiene: one pass that normalises, filters and counts.

Every input row ends up in exactly one place, kept or dropped for exactly one reason, and the report says how many of each, so
`total == kept + sum(dropped)` always holds and is tested. The checks run in a fixed order, so a row that fails two gets the
first reason: empty, syntax, role account, disposable domain, suppressed, duplicate. Duplicate comes last on purpose: the first row of an
address is kept only if it passed everything else, so a bad first row never hides a good second one.

Rows are dicts (a CSV) or a grid of strings with a header row (what the Google Sheets API returns for `values.get`).
"""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass, field
from pathlib import Path

from . import emails
from .suppression import Suppression

REASONS = ("empty", "syntax", "role_account", "disposable_domain", "suppressed", "duplicate")
EMAIL_HEADERS = ("email", "e-mail", "email address", "emailaddress", "work email", "business email")


@dataclass(frozen=True)
class HygieneConfig:
    email_column: str | None = None
    role_accounts: frozenset[str] = emails.DEFAULT_ROLE_ACCOUNTS
    disposable_domains: frozenset[str] = emails.DEFAULT_DISPOSABLE_DOMAINS
    drop_roles: bool = True
    strip_plus: bool = True
    fold_gmail_dots: bool = False


@dataclass
class Dropped:
    row_number: int  # 1 based, counting data rows (the header is not a row)
    email: str
    reason: str


@dataclass
class CleanResult:
    fieldnames: list[str]
    kept: list[dict[str, str]] = field(default_factory=list)
    dropped: list[Dropped] = field(default_factory=list)
    total: int = 0

    @property
    def counts(self) -> dict[str, int]:
        out = {reason: 0 for reason in REASONS}
        for d in self.dropped:
            out[d.reason] += 1
        return out


def find_email_column(fieldnames: list[str], configured: str | None = None) -> str:
    if configured:
        if configured not in fieldnames:
            raise ValueError(f"the email column {configured!r} is not in the header")
        return configured
    for name in fieldnames:
        if name.strip().lower() in EMAIL_HEADERS:
            return name
    raise ValueError("no email column found: name it in the header (email, e-mail, email address) or pass --email-column")


def clean_rows(rows: list[dict[str, str]], fieldnames: list[str], cfg: HygieneConfig = HygieneConfig(), suppression: Suppression | None = None) -> CleanResult:
    column = find_email_column(fieldnames, cfg.email_column)
    sup = suppression or Suppression(strip_plus=cfg.strip_plus)
    result = CleanResult(fieldnames=list(fieldnames))
    seen: set[str] = set()
    for number, row in enumerate(rows, 1):
        result.total += 1
        address = emails.normalise(row.get(column))
        reason: str | None = None
        if not address:
            reason = "empty"
        elif emails.syntax_problem(address) is not None:
            reason = "syntax"
        elif cfg.drop_roles and emails.is_role(address, cfg.role_accounts):
            reason = "role_account"
        elif emails.is_disposable(address, cfg.disposable_domains):
            reason = "disposable_domain"
        elif sup.matches(address) is not None:
            reason = "suppressed"
        else:
            key = emails.dedupe_key(address, strip_plus=cfg.strip_plus, fold_gmail_dots=cfg.fold_gmail_dots)
            if key in seen:
                reason = "duplicate"
            else:
                seen.add(key)
        if reason:
            result.dropped.append(Dropped(number, address or str(row.get(column) or ""), reason))
        else:
            result.kept.append({**row, column: address})
    return result


def clean_grid(values: list[list[str]], cfg: HygieneConfig = HygieneConfig(), suppression: Suppression | None = None) -> tuple[list[list[str]], CleanResult]:
    """Sheets shape in, Sheets shape out: the first row is the header and a short row is padded with empty cells."""
    if not values:
        raise ValueError("the grid is empty: it needs a header row")
    header = [str(c) for c in values[0]]
    rows = [{h: (str(r[i]) if i < len(r) else "") for i, h in enumerate(header)} for r in values[1:]]
    result = clean_rows(rows, header, cfg, suppression)
    return [header] + [[r[h] for h in header] for r in result.kept], result


def read_csv(path: str | Path) -> tuple[list[dict[str, str]], list[str]]:
    with open(path, encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        names = list(reader.fieldnames or [])
        rows = [{k: (v or "") for k, v in row.items() if k is not None} for row in reader]
    return rows, names


def write_csv(path: str | Path, rows: list[dict[str, str]], fieldnames: list[str]) -> None:
    with open(path, "w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames, extrasaction="ignore", lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def write_dropped_csv(path: str | Path, dropped: list[Dropped]) -> None:
    with open(path, "w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh, lineterminator="\n")
        writer.writerow(["row", "email", "reason"])
        for d in dropped:
            writer.writerow([d.row_number, d.email, d.reason])


def format_report(result: CleanResult) -> str:
    counts = result.counts
    lines = [f"rows in      {result.total:>7}", f"rows kept    {len(result.kept):>7}", f"rows dropped {len(result.dropped):>7}"]
    for reason in REASONS:
        lines.append(f"  {reason:<18}{counts[reason]:>7}")
    return "\n".join(lines)


def report_to_csv(result: CleanResult) -> str:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(["measure", "count"])
    writer.writerow(["rows_in", result.total])
    writer.writerow(["rows_kept", len(result.kept)])
    for reason, n in result.counts.items():
        writer.writerow([f"dropped_{reason}", n])
    return out.getvalue()
