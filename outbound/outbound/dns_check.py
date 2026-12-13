"""Deliverability checks on a sending domain's DNS: SPF, DKIM, DMARC and MX.

The rules start from `hosting-lab/scripts/dns_check.py` in my wordpress-elementor-lab repository (same author, same helpers: `txt_values`,
`leads_to_address`, `server_query`) and change in four places for a cold email domain:
  - SPF is also counted for DNS lookups (RFC 7208 allows 10 `include`, `a`, `mx`, `ptr`, `exists` and `redirect` terms in total, counted through the
    includes), and `+all` and `?all` fail where the lab only asked for an ending;
  - DKIM is looked for under a list of selectors (a sending platform picks its own) and a key may sit behind a CNAME;
  - DMARC must carry `rua=` so someone receives the reports, and a `p=none` policy is a warning;
  - there is no www or shop check, and no old against new server comparison.

A rule function takes `query(name, rtype) -> list[str]` so the tests feed it a dict and the command line feeds it a JSON file or a name server.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

Query = Callable[[str, str], list[str]]

SPF_LOOKUP_LIMIT = 10
DEFAULT_DKIM_SELECTORS = ("google", "selector1", "selector2", "k1", "default", "s1", "s2")
COUNTED_TERMS = ("include", "a", "mx", "ptr", "exists", "redirect")
MAX_SPF_DEPTH = 10
DMARC_POLICIES = ("none", "quarantine", "reject")


@dataclass(frozen=True)
class Finding:
    code: str
    severity: str  # "fail" or "warn"
    message: str


def fqdn(domain: str, label: str) -> str:
    return domain if not label else label + "." + domain


def txt_values(query: Query, name: str) -> list[str]:
    """TXT strings with the quotes and the 255 character splits removed. A CNAME is followed once, as a resolver would."""
    values = query(name, "TXT")
    if not values:
        for target in query(name, "CNAME")[:1]:
            values = query(target.rstrip("."), "TXT")
    return [v.replace('" "', "").strip('"') for v in values]


def leads_to_address(query: Query, name: str, depth: int = 0) -> bool:
    """True when the name has an address, following a CNAME up to five steps (from the lab's dns_check.py)."""
    if query(name, "A") or query(name, "AAAA"):
        return True
    if depth >= 5:
        return False
    return any(leads_to_address(query, target.rstrip("."), depth + 1) for target in query(name, "CNAME"))


def spf_records(query: Query, domain: str) -> list[str]:
    return [v for v in txt_values(query, domain) if v.lower().startswith("v=spf1")]


def _term_name(term: str) -> str:
    term = term.lstrip("+-~?")
    for sep in (":", "=", "/"):
        term = term.split(sep, 1)[0]
    return term.lower()


def count_spf_lookups(query: Query, domain: str, record: str, _seen: set[str] | None = None, _depth: int = 0) -> int:
    """DNS lookups an SPF check makes for this record: every counted term, and recursively the terms of each include and redirect."""
    seen = _seen if _seen is not None else {domain.lower()}
    total = 0
    for term in record.split()[1:]:
        name = _term_name(term)
        if name not in COUNTED_TERMS:
            continue
        total += 1
        if name in ("include", "redirect") and _depth < MAX_SPF_DEPTH:
            sep = ":" if name == "include" else "="
            target = term.split(sep, 1)[1].lower() if sep in term else ""
            if target and target not in seen:
                seen.add(target)
                nested = spf_records(query, target)
                if nested:
                    total += count_spf_lookups(query, target, nested[0], seen, _depth + 1)
    return total


def check_spf(domain: str, query: Query, limit: int = SPF_LOOKUP_LIMIT) -> list[Finding]:
    found: list[Finding] = []
    spf = spf_records(query, domain)
    if not spf:
        return [Finding("SPF_MISSING", "fail", f"no SPF record at {domain}")]
    if len(spf) > 1:
        return [Finding("SPF_MULTIPLE", "fail", f"{len(spf)} SPF records at {domain}, a receiver reads none of them")]
    record = spf[0]
    terms = record.split()
    last = terms[-1].lower()
    if last in ("+all", "all", "?all"):
        found.append(Finding("SPF_ENDS", "fail", f"the SPF record ends in {last}, which lets any server send as this domain"))
    elif last not in ("-all", "~all") and not any(t.lower().startswith("redirect=") for t in terms):
        found.append(Finding("SPF_ENDS", "fail", "the SPF record does not end in -all or ~all"))
    lookups = count_spf_lookups(query, domain, record)
    if lookups > limit:
        found.append(Finding("SPF_LOOKUPS", "fail", f"the SPF record needs {lookups} DNS lookups, the limit is {limit}, so receivers return a permanent error"))
    return found


def _dkim_key_state(query: Query, domain: str, selector: str) -> str:
    """`key`, `empty` (a record with p= and nothing after it, which is a revoked key) or `none`."""
    for value in txt_values(query, fqdn(domain, selector + "._domainkey")):
        tags = dict(part.strip().split("=", 1) for part in value.split(";") if "=" in part)
        if "p" not in tags and not value.lower().startswith("v=dkim1"):
            continue
        return "key" if tags.get("p", "").strip() else "empty"
    return "none"


def check_dkim(domain: str, query: Query, selectors: tuple[str, ...] = DEFAULT_DKIM_SELECTORS) -> list[Finding]:
    if not selectors:
        return [Finding("DKIM_NO_SELECTORS", "warn", "no DKIM selector was given, so DKIM was not checked")]
    states = {s: _dkim_key_state(query, domain, s) for s in selectors}
    if any(v == "key" for v in states.values()):
        return []
    empty = [s for s, v in states.items() if v == "empty"]
    if empty:
        return [Finding("DKIM_NO_KEY", "fail", f"the DKIM record at {empty[0]}._domainkey.{domain} has no key (p= is empty)")]
    return [Finding("DKIM_MISSING", "fail", f"no DKIM key under any of the selectors tried: {', '.join(selectors)}")]


def check_dmarc(domain: str, query: Query) -> list[Finding]:
    records = [v for v in txt_values(query, fqdn(domain, "_dmarc")) if v.lower().startswith("v=dmarc1")]
    if not records:
        return [Finding("DMARC_MISSING", "fail", f"no DMARC record at _dmarc.{domain}")]
    if len(records) > 1:
        return [Finding("DMARC_MULTIPLE", "fail", f"{len(records)} DMARC records at _dmarc.{domain}, receivers ignore them")]
    tags = {}
    for part in records[0].split(";"):
        if "=" in part:
            key, value = part.split("=", 1)
            tags[key.strip().lower()] = value.strip()
    found: list[Finding] = []
    policy = tags.get("p", "").lower()
    if policy not in DMARC_POLICIES:
        found.append(Finding("DMARC_NO_POLICY", "fail", "the DMARC record has no valid p= policy (none, quarantine or reject)"))
    elif policy == "none":
        found.append(Finding("DMARC_P_NONE", "warn", "the DMARC policy is p=none, which only monitors"))
    if not tags.get("rua", "").lower().startswith("mailto:"):
        found.append(Finding("DMARC_NO_RUA", "fail", "the DMARC record has no rua=mailto: address, so no one receives the reports"))
    return found


def check_mx(domain: str, query: Query) -> list[Finding]:
    mx = query(domain, "MX")
    if not mx:
        return [Finding("MX_MISSING", "fail", f"no MX record at {domain}")]
    found = []
    for rec in mx:
        target = rec.split()[-1].rstrip(".")
        if not leads_to_address(query, target):
            found.append(Finding("MX_NO_ADDRESS", "fail", f"the MX target {target} has no address"))
    return found


def check_domain(domain: str, query: Query, *, dkim_selectors: tuple[str, ...] = DEFAULT_DKIM_SELECTORS, spf_limit: int = SPF_LOOKUP_LIMIT) -> list[Finding]:
    domain = domain.strip().lower().rstrip(".")
    return check_spf(domain, query, spf_limit) + check_dkim(domain, query, dkim_selectors) + check_dmarc(domain, query) + check_mx(domain, query)


def dict_query(records: dict[str, list[str]]) -> Query:
    """A query over a saved zone: keys are `name|TYPE` (for example `example.com|TXT`)."""

    def query(name: str, rtype: str) -> list[str]:
        return list(records.get(f"{name.lower().rstrip('.')}|{rtype.upper()}", []))

    return query


def server_query(address: str) -> Query:
    """Ask a real name server (needs dnspython: `pip install dnspython`). Taken from the lab's dns_check.py."""
    import dns.exception
    import dns.resolver

    host, _, port = address.rpartition(":")
    resolver = dns.resolver.Resolver(configure=False)
    resolver.nameservers = [host]
    resolver.port = int(port)
    resolver.lifetime = 4

    def query(name: str, rtype: str) -> list[str]:
        try:
            answer = resolver.resolve(name, rtype, raise_on_no_answer=False)
        except (dns.resolver.NXDOMAIN, dns.resolver.NoNameservers, dns.exception.Timeout):
            return []
        return sorted(r.to_text() for r in answer) if answer.rrset else []

    return query
