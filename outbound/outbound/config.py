"""The JSON config: names of environment variables, never a secret.

A key, a token or an account id is read only from the environment variable the config names. A file that holds `api_key`, `token`, `secret` or
`password` as a key is refused whole, and so is a key this reader does not know, so a typo cannot silently turn a setting off.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import emails
from .enrich import DEFAULT_RUN_CAP
from .http import ConfigError
from .hygiene import HygieneConfig
from .report import DEFAULT_BOUNCE_ALERT_PCT
from .verify import VENDORS
from .verify.base import DEFAULT_SINGLE_CALL_CAP

ENV_NAME = re.compile(r"^[A-Z][A-Z0-9_]{1,63}$")
LITERAL_SECRET_KEYS = {"api_key", "apikey", "key", "token", "secret", "password", "access_token", "bearer"}
ALLOWED = {
    "instantly": {"base_url", "api_key_env"},
    "smartlead": {"base_url", "api_key_env"},
    "acquisity": {"base_url", "api_key_env", "workspace_id_env"},
    "verifier": {"vendor", "api_key_env", "base_url", "single_call_cap"},
    "enrichment": {"api_key_env", "base_url", "run_cap"},
    "highlevel": {"base_url", "token_env", "location_id_env", "pipeline_id_env", "stage_id_env"},
    "hygiene": {"email_column", "role_accounts", "extra_role_accounts", "extra_disposable_domains", "drop_roles", "strip_plus", "fold_gmail_dots"},
    "report": {"bounce_alert_pct"},
    "paths": {"suppression", "ledger"},
}


@dataclass
class Config:
    instantly: dict[str, Any] = field(default_factory=dict)
    smartlead: dict[str, Any] = field(default_factory=dict)
    acquisity: dict[str, Any] = field(default_factory=dict)
    verifier: dict[str, Any] = field(default_factory=dict)
    enrichment: dict[str, Any] = field(default_factory=dict)
    highlevel: dict[str, Any] = field(default_factory=dict)
    hygiene: HygieneConfig = HygieneConfig()
    bounce_alert_pct: float = DEFAULT_BOUNCE_ALERT_PCT
    suppression_path: str = "suppression.txt"
    ledger_path: str = "routed.db"


def _walk_for_secrets(node: Any, where: str) -> None:
    if isinstance(node, dict):
        for key, value in node.items():
            if isinstance(key, str) and key.lower() in LITERAL_SECRET_KEYS:
                raise ConfigError(f"{where}.{key}: a secret is never written in the config, name an environment variable with {key}_env")
            _walk_for_secrets(value, f"{where}.{key}")
    elif isinstance(node, list):
        for i, value in enumerate(node):
            _walk_for_secrets(value, f"{where}[{i}]")


def _env_name(section: str, raw: dict[str, Any], key: str, required: bool = False) -> None:
    value = raw.get(key)
    if value is None:
        if required:
            raise ConfigError(f"{section}.{key} is required")
        return
    if not isinstance(value, str) or not ENV_NAME.match(value):
        raise ConfigError(f"{section}.{key} must be the NAME of an environment variable (capitals, digits and underscores), not a value")


def parse_config(raw: Any) -> Config:
    if not isinstance(raw, dict):
        raise ConfigError("the config must be a JSON object")
    _walk_for_secrets(raw, "config")
    for section, body in raw.items():
        if section not in ALLOWED:
            raise ConfigError(f"unknown config section {section!r}")
        if not isinstance(body, dict):
            raise ConfigError(f"config.{section} must be an object")
        unknown = set(body) - ALLOWED[section]
        if unknown:
            raise ConfigError(f"config.{section} has unknown key(s): {', '.join(sorted(unknown))}")
    cfg = Config()
    if "instantly" in raw:
        _env_name("instantly", raw["instantly"], "api_key_env", required=True)
        cfg.instantly = dict(raw["instantly"])
    if "smartlead" in raw:
        _env_name("smartlead", raw["smartlead"], "api_key_env", required=True)
        cfg.smartlead = dict(raw["smartlead"])
    if "acquisity" in raw:
        _env_name("acquisity", raw["acquisity"], "api_key_env", required=True)
        _env_name("acquisity", raw["acquisity"], "workspace_id_env", required=True)
        cfg.acquisity = dict(raw["acquisity"])
    if "verifier" in raw:
        v = raw["verifier"]
        if v.get("vendor") not in VENDORS:
            raise ConfigError(f"verifier.vendor must be one of {', '.join(sorted(VENDORS))}")
        _env_name("verifier", v, "api_key_env", required=True)
        cap = v.get("single_call_cap", DEFAULT_SINGLE_CALL_CAP)
        if isinstance(cap, bool) or not isinstance(cap, int) or cap < 1:
            raise ConfigError("verifier.single_call_cap must be a whole number of at least 1")
        cfg.verifier = {**v, "single_call_cap": cap}
    if "enrichment" in raw:
        e = raw["enrichment"]
        _env_name("enrichment", e, "api_key_env", required=True)
        cap = e.get("run_cap", DEFAULT_RUN_CAP)
        if isinstance(cap, bool) or not isinstance(cap, int) or cap < 1:
            raise ConfigError("enrichment.run_cap must be a whole number of at least 1")
        cfg.enrichment = {**e, "run_cap": cap}
    if "highlevel" in raw:
        h = raw["highlevel"]
        for key in ("token_env", "location_id_env", "pipeline_id_env"):
            _env_name("highlevel", h, key, required=True)
        _env_name("highlevel", h, "stage_id_env")
        cfg.highlevel = dict(h)
    if "hygiene" in raw:
        cfg.hygiene = _parse_hygiene(raw["hygiene"])
    if "report" in raw:
        pct = raw["report"].get("bounce_alert_pct", DEFAULT_BOUNCE_ALERT_PCT)
        if isinstance(pct, bool) or not isinstance(pct, (int, float)) or not 0 < pct <= 100:
            raise ConfigError("report.bounce_alert_pct must be a number above 0 and at most 100")
        cfg.bounce_alert_pct = float(pct)
    if "paths" in raw:
        cfg.suppression_path = str(raw["paths"].get("suppression", cfg.suppression_path))
        cfg.ledger_path = str(raw["paths"].get("ledger", cfg.ledger_path))
    return cfg


def _parse_hygiene(h: dict[str, Any]) -> HygieneConfig:
    def names(key: str) -> frozenset[str]:
        value = h.get(key, [])
        if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
            raise ConfigError(f"hygiene.{key} must be a list of text values")
        return frozenset(x.strip().lower() for x in value if x.strip())

    for flag in ("drop_roles", "strip_plus", "fold_gmail_dots"):
        if flag in h and not isinstance(h[flag], bool):
            raise ConfigError(f"hygiene.{flag} must be true or false")
    roles = names("role_accounts") if "role_accounts" in h else emails.DEFAULT_ROLE_ACCOUNTS
    return HygieneConfig(
        email_column=h.get("email_column"),
        role_accounts=roles | names("extra_role_accounts"),
        disposable_domains=emails.DEFAULT_DISPOSABLE_DOMAINS | names("extra_disposable_domains"),
        drop_roles=h.get("drop_roles", True),
        strip_plus=h.get("strip_plus", True),
        fold_gmail_dots=h.get("fold_gmail_dots", False),
    )


def load_config(path: str | Path) -> Config:
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ConfigError(f"config file not found: {path}") from None
    except ValueError:
        raise ConfigError(f"config file is not valid JSON: {path}") from None
    return parse_config(raw)
