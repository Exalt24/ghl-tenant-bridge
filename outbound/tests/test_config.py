from __future__ import annotations

import json

import pytest

from outbound.config import load_config, parse_config
from outbound.http import ConfigError


def good():
    return {
        "instantly": {"api_key_env": "INSTANTLY_API_KEY"},
        "verifier": {"vendor": "zerobounce", "api_key_env": "ZEROBOUNCE_API_KEY"},
        "highlevel": {"token_env": "GHL_TOKEN", "location_id_env": "GHL_LOCATION_ID", "pipeline_id_env": "GHL_PIPELINE_ID"},
        "hygiene": {"extra_role_accounts": ["Ceo"], "extra_disposable_domains": ["burn.example"], "strip_plus": False},
        "report": {"bounce_alert_pct": 3},
        "paths": {"suppression": "s.txt", "ledger": "l.db"},
    }


def test_positive_control_a_complete_config_parses():
    cfg = parse_config(good())
    assert cfg.verifier["vendor"] == "zerobounce" and cfg.verifier["single_call_cap"] == 200
    assert "ceo" in cfg.hygiene.role_accounts and "info" in cfg.hygiene.role_accounts and "burn.example" in cfg.hygiene.disposable_domains and cfg.hygiene.strip_plus is False
    assert (cfg.bounce_alert_pct, cfg.suppression_path, cfg.ledger_path) == (3.0, "s.txt", "l.db")
    assert parse_config({}).bounce_alert_pct == 2.0


@pytest.mark.parametrize("key", ["api_key", "apikey", "token", "secret", "password", "key", "bearer", "access_token"])
def test_a_literal_secret_key_anywhere_in_the_file_refuses_the_whole_config_without_echoing_the_value(key):
    raw = good()
    raw["instantly"][key] = "sk-live-VERYSECRETVALUE"
    with pytest.raises(ConfigError) as exc:
        parse_config(raw)
    assert "VERYSECRETVALUE" not in str(exc.value) and key in str(exc.value)
    nested = good()
    nested["hygiene"]["extra_role_accounts"] = [{"token": "VERYSECRETVALUE"}]
    with pytest.raises(ConfigError) as exc:
        parse_config(nested)
    assert "VERYSECRETVALUE" not in str(exc.value)


@pytest.mark.parametrize("value", ["sk-live-abc123", "my key", "lower_case", "X", "A" * 70])
def test_an_env_name_field_that_holds_a_value_is_refused(value):
    raw = good()
    raw["instantly"]["api_key_env"] = value
    with pytest.raises(ConfigError, match="NAME of an environment variable"):
        parse_config(raw)


def test_unknown_sections_and_keys_are_refused_so_a_typo_cannot_turn_a_setting_off():
    with pytest.raises(ConfigError, match="unknown config section"):
        parse_config({"instantlyy": {}})
    raw = good()
    raw["hygiene"]["strip_pluss"] = True
    with pytest.raises(ConfigError, match="unknown key"):
        parse_config(raw)
    with pytest.raises(ConfigError, match="JSON object"):
        parse_config([])
    with pytest.raises(ConfigError, match="must be an object"):
        parse_config({"report": 3})


@pytest.mark.parametrize(
    "patch,match",
    [
        (("verifier", "vendor", "bouncer"), "verifier.vendor"),
        (("verifier", "single_call_cap", 0), "single_call_cap"),
        (("verifier", "single_call_cap", True), "single_call_cap"),
        (("report", "bounce_alert_pct", 0), "bounce_alert_pct"),
        (("report", "bounce_alert_pct", 101), "bounce_alert_pct"),
        (("report", "bounce_alert_pct", "2"), "bounce_alert_pct"),
        (("hygiene", "drop_roles", "yes"), "true or false"),
        (("hygiene", "extra_role_accounts", "ceo"), "list of text"),
    ],
)
def test_bad_values_are_refused_with_the_setting_named(patch, match):
    raw = good()
    raw[patch[0]][patch[1]] = patch[2]
    with pytest.raises(ConfigError, match=match):
        parse_config(raw)


def test_required_names_are_required():
    raw = good()
    del raw["highlevel"]["pipeline_id_env"]
    with pytest.raises(ConfigError, match="pipeline_id_env is required"):
        parse_config(raw)
    with pytest.raises(ConfigError, match="api_key_env is required"):
        parse_config({"instantly": {}})


def test_a_file_that_is_missing_or_not_json_is_a_config_error(tmp_path):
    with pytest.raises(ConfigError, match="not found"):
        load_config(tmp_path / "none.json")
    bad = tmp_path / "bad.json"
    bad.write_text("{nope", encoding="utf-8")
    with pytest.raises(ConfigError, match="not valid JSON"):
        load_config(bad)
    ok = tmp_path / "ok.json"
    ok.write_text(json.dumps(good()), encoding="utf-8")
    assert load_config(ok).verifier["vendor"] == "zerobounce"
