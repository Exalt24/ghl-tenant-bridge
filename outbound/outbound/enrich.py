"""Prospect enrichment through Hunter, and splitting an enriched list into segments.

Written from https://hunter.io/api-documentation/v2 (read 2026-12-15, see contracts/hunter/SOURCE.md):

    GET /v2/people/find?email=<address>      -> 200 {"data": {...person...}} | 404 nothing known | 451 {"errors": [{"details": "claimed_email"...}]}
    GET /v2/companies/find?domain=<domain>   -> 200 {"data": {...company...}} | 404 nothing known
    the key travels in the header X-API-KEY; both endpoints are limited to 15 requests a second and 500 a minute

Rules, each with a test:
- A 451 means the person asked Hunter to stop processing their data. The page says not to process the address "in any way", so the row is
  dropped from the output and the address goes to the suppression list; it is never written enriched and never sent on.
- A company is looked up once per domain for the whole run, and never for a free mail domain (the company behind gmail.com is Google, not the lead).
- A 404 is a normal answer (`not_found`), not an error. An auth failure stops the run, any other vendor error is recorded on the row.
- A list over the run cap is refused, not truncated, like `verify`.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import emails
from .http import ApiClient, ConfigError, Http, VendorError
from .suppression import Suppression
from .verify.base import read_key

BASE_URL = "https://api.hunter.io"
DEFAULT_RUN_CAP = 200
FREE_MAIL_DOMAINS = frozenset({"gmail.com", "googlemail.com", "yahoo.com", "outlook.com", "hotmail.com", "live.com", "icloud.com", "aol.com", "proton.me", "protonmail.com", "gmx.com", "yandex.com"})
ADDED_COLUMNS = ("first_name", "last_name", "job_title", "seniority", "company_name", "industry", "employees", "country", "enrich_status")
STATUSES = ("enriched", "person_only", "company_only", "not_found", "free_mail", "error")


@dataclass(frozen=True)
class Lookup:
    """`status` is found, not_found or claimed; `data` holds the vendor's `data` object when found."""

    status: str
    data: dict[str, Any] = field(default_factory=dict)


class Hunter(ApiClient):
    vendor = "hunter"

    def __init__(self, api_key: str, base_url: str = BASE_URL, **kw: Any) -> None:
        super().__init__(base_url, **kw)
        self._key = api_key

    def __repr__(self) -> str:
        return f"Hunter(base_url={self.base_url!r})"

    @classmethod
    def from_env(cls, key_env: str, base_url: str = BASE_URL, env: dict[str, str] | None = None, http: Http | None = None, **kw: Any) -> "Hunter":
        return cls(read_key(env, key_env, "hunter"), base_url, http=http, **kw)

    def _find(self, path: str, params: dict[str, str]) -> Lookup:
        res = self.request("GET", path, params=params, headers={"X-API-KEY": self._key})
        if res.status in (401, 403):
            raise VendorError("auth", self.vendor, f"http {res.status}")
        if res.status == 404:
            return Lookup("not_found")
        if res.status == 451:
            return Lookup("claimed")
        if res.status != 200:
            raise VendorError("bad_request", self.vendor, f"http {res.status}")
        try:
            body = res.json()
        except ValueError:
            raise VendorError("bad_response", self.vendor, "not JSON") from None
        data = body.get("data") if isinstance(body, dict) else None
        if not isinstance(data, dict):
            raise VendorError("bad_response", self.vendor, "no data object")
        return Lookup("found", data)

    def person(self, email: str) -> Lookup:
        return self._find("/v2/people/find", {"email": email})

    def company(self, domain: str) -> Lookup:
        return self._find("/v2/companies/find", {"domain": domain})


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def person_fields(data: dict[str, Any]) -> dict[str, str]:
    name = data.get("name") if isinstance(data.get("name"), dict) else {}
    job = data.get("employment") if isinstance(data.get("employment"), dict) else {}
    geo = data.get("geo") if isinstance(data.get("geo"), dict) else {}
    return {
        "first_name": _text(name.get("givenName")),
        "last_name": _text(name.get("familyName")),
        "job_title": _text(job.get("title")),
        "seniority": _text(job.get("seniority")),
        "country": _text(geo.get("countryCode")),
    }


def company_fields(data: dict[str, Any]) -> dict[str, str]:
    category = data.get("category") if isinstance(data.get("category"), dict) else {}
    metrics = data.get("metrics") if isinstance(data.get("metrics"), dict) else {}
    geo = data.get("geo") if isinstance(data.get("geo"), dict) else {}
    return {
        "company_name": _text(data.get("name")),
        "industry": _text(category.get("industry")),
        "employees": _text(metrics.get("employees")),
        "company_country": _text(geo.get("countryCode")),
    }


@dataclass
class EnrichResult:
    rows: list[dict[str, str]] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)  # addresses whose owner asked for no processing
    errors: list[tuple[str, str]] = field(default_factory=list)

    def counts(self) -> dict[str, int]:
        out = {s: 0 for s in STATUSES}
        for r in self.rows:
            out[r["enrich_status"].split(":")[0]] += 1
        return out


def _fill(row: dict[str, str], values: dict[str, str]) -> None:
    """A value the list already holds is the list owner's and stays; the vendor fills only blanks."""
    for key, value in values.items():
        if value and not (row.get(key) or "").strip():
            row[key] = value


def enrich_rows(client: Hunter, rows: list[dict[str, str]], email_column: str, suppression: Suppression, *, run_cap: int = DEFAULT_RUN_CAP) -> EnrichResult:
    if len(rows) > run_cap:
        raise ConfigError(f"{len(rows)} rows is over the run cap of {run_cap}: hunter allows 500 requests a minute and this command makes one or two per row")
    out = EnrichResult()
    companies: dict[str, Lookup | None] = {}
    for row in rows:
        address = emails.normalise(row.get(email_column))
        new = {**row, **{c: "" for c in ADDED_COLUMNS if c not in row}}
        try:
            person = client.person(address)
            if person.status == "claimed":
                out.removed.append(address)
                suppression.add(address)
                continue
            _, domain = emails.split_address(address)
            company = None
            if domain and domain not in FREE_MAIL_DOMAINS:
                if domain not in companies:
                    companies[domain] = client.company(domain)
                company = companies[domain]
        except VendorError as exc:
            if exc.kind in ("auth", "credits"):
                raise
            out.errors.append((address, exc.kind))
            new["enrich_status"] = f"error:{exc.kind}"
            out.rows.append(new)
            continue
        if person.status == "found":
            _fill(new, person_fields(person.data))
        if company is not None and company.status == "found":
            fields = company_fields(company.data)
            _fill(new, {**{k: v for k, v in fields.items() if k != "company_country"}, "country": fields["company_country"]})
        has_person, has_company = person.status == "found", company is not None and company.status == "found"
        if has_person and has_company:
            new["enrich_status"] = "enriched"
        elif has_person:
            new["enrich_status"] = "person_only"
        elif has_company:
            new["enrich_status"] = "company_only"
        elif company is None:
            new["enrich_status"] = "free_mail"
        else:
            new["enrich_status"] = "not_found"
        out.rows.append(new)
    return out


def segment_rows(rows: list[dict[str, str]], column: str) -> dict[str, list[dict[str, str]]]:
    """Group rows by the value of one column; a blank value goes to `unknown`, and the order of rows inside a group is kept."""
    if rows and column not in rows[0]:
        raise ConfigError(f"no column named {column!r} to segment by")
    groups: dict[str, list[dict[str, str]]] = {}
    for row in rows:
        key = (row.get(column) or "").strip().lower() or "unknown"
        groups.setdefault(key, []).append(row)
    return groups


def segment_file_name(prefix: str, key: str) -> str:
    safe = "".join(ch if ch.isalnum() else "_" for ch in key).strip("_") or "unknown"
    return f"{prefix}_{safe}.csv"


def write_segments(directory: str | Path, prefix: str, groups: dict[str, list[dict[str, str]]], names: list[str]) -> list[tuple[Path, int]]:
    folder = Path(directory)
    folder.mkdir(parents=True, exist_ok=True)
    written: list[tuple[Path, int]] = []
    for key, rows in sorted(groups.items()):
        path = folder / segment_file_name(prefix, key)
        n = 2
        while path in [p for p, _ in written]:  # two values that spell the same file name must not overwrite each other
            path = folder / segment_file_name(prefix, f"{key}_{n}")
            n += 1
        with open(path, "w", encoding="utf-8", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=names, lineterminator="\n")
            writer.writeheader()
            writer.writerows(rows)
        written.append((path, len(rows)))
    return written
