"""Email address rules for a cold list: syntax, role accounts, disposable domains and the key two spellings of one mailbox share.

The syntax rule is stricter than RFC 5322 on purpose: a sending tool and a verification vendor both refuse the odd forms (quoted local
parts, comments, IP literals, non ASCII), so a list that keeps them only fails later and costs a credit.
"""

from __future__ import annotations

import re

MAX_ADDRESS_CHARS = 254
MAX_LOCAL_CHARS = 64
MAX_LABEL_CHARS = 63
_LOCAL_CHARS = re.compile(r"^[A-Za-z0-9!#$%&'*+/=?^_`{|}~.-]+$")
_LABEL = re.compile(r"^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?$")
_TLD = re.compile(r"^(?:[a-z]{2,63}|xn--[a-z0-9-]{2,59})$")

# Mailboxes that belong to a function, not a person. Replies to them are rare and complaints are common. Configurable per run.
DEFAULT_ROLE_ACCOUNTS = frozenset(
    {
        "abuse", "accounts", "admin", "administrator", "billing", "contact", "customerservice", "enquiries", "enquiry", "help", "hello",
        "hostmaster", "hr", "info", "jobs", "legal", "mailer-daemon", "marketing", "noreply", "no-reply", "office", "orders", "postmaster",
        "press", "privacy", "recruiting", "sales", "security", "service", "support", "team", "webmaster",
    }
)

# A small built in list of throwaway mail domains. A subdomain of one of these counts too. Extend it per run from the config.
DEFAULT_DISPOSABLE_DOMAINS = frozenset(
    {
        "mailinator.com", "guerrillamail.com", "guerrillamail.net", "guerrillamail.org", "sharklasers.com", "grr.la", "10minutemail.com",
        "10minutemail.net", "tempmail.com", "temp-mail.org", "throwawaymail.com", "yopmail.com", "yopmail.net", "trashmail.com",
        "getnada.com", "maildrop.cc", "dispostable.com", "fakeinbox.com", "mintemail.com", "mailnesia.com", "emailondeck.com", "mytemp.email",
        "tempinbox.com", "spamgourmet.com", "mohmal.com", "burnermail.io", "discard.email", "moakt.com", "tmpmail.org", "mail-temporary.com",
    }
)


def normalise(raw: object) -> str:
    """Trim, drop a surrounding `<>` or a `mailto:` prefix, and lower case. Returns "" for anything that is not text."""
    if not isinstance(raw, str):
        return ""
    text = raw.strip().strip("<>").strip()
    if text.lower().startswith("mailto:"):
        text = text[7:]
    return text.strip().lower()


def split_address(address: str) -> tuple[str, str]:
    local, _, domain = address.rpartition("@")
    return local, domain


def syntax_problem(address: str) -> str | None:
    """None when the address passes, otherwise a short reason that never repeats the address."""
    if not address:
        return "empty"
    if len(address) > MAX_ADDRESS_CHARS:
        return "too long"
    if address.count("@") != 1:
        return "needs exactly one @"
    local, domain = split_address(address)
    if not local or not domain:
        return "empty local part or domain"
    if len(local) > MAX_LOCAL_CHARS:
        return "local part too long"
    if not _LOCAL_CHARS.match(local) or local.startswith(".") or local.endswith(".") or ".." in local:
        return "bad local part"
    labels = domain.split(".")
    if len(labels) < 2:
        return "domain has no dot"
    if any(len(label) > MAX_LABEL_CHARS or not _LABEL.match(label) for label in labels):
        return "bad domain"
    if not _TLD.match(labels[-1]):
        return "bad top level domain"
    return None


def local_base(local: str, strip_plus: bool = True) -> str:
    return local.split("+", 1)[0] if strip_plus else local


def dedupe_key(address: str, *, strip_plus: bool = True, fold_gmail_dots: bool = False) -> str:
    """The key two spellings of one mailbox share: case folded, and `name+tag@` read as `name@`. Gmail dot folding is off unless asked,
    because on other providers `a.b@` and `ab@` are different people."""
    local, domain = split_address(address)
    local = local_base(local, strip_plus)
    if fold_gmail_dots and domain in ("gmail.com", "googlemail.com"):
        local = local.replace(".", "")
        domain = "gmail.com"
    return f"{local}@{domain}"


def is_role(address: str, roles: frozenset[str] = DEFAULT_ROLE_ACCOUNTS) -> bool:
    local, _ = split_address(address)
    return local_base(local).lower() in roles


def is_disposable(address: str, domains: frozenset[str] = DEFAULT_DISPOSABLE_DOMAINS) -> bool:
    _, domain = split_address(address)
    parts = domain.split(".")
    return any(".".join(parts[i:]) in domains for i in range(len(parts) - 1))
