"""The three verification clients against their stand-in servers: one interface, a documented verdict mapping, errors, rate limits and the key."""

from __future__ import annotations

import json
import logging
import random
from pathlib import Path

import pytest

from outbound import redact
from outbound.http import ConfigError, VendorError, check_base_url
from outbound.verify import VENDORS, make_verifier, verify_many
from outbound.verify import millionverifier, neverbounce, zerobounce
from outbound.verify.base import VERDICTS

from .fakes.verifiers import MV_KEY, NB_KEY, ZB_KEY

CONTRACTS = Path(__file__).resolve().parent.parent / "contracts"


def client(vendor, fake, env, clock, **kw):
    suffix = {"millionverifier": "", "neverbounce": "/v4.2", "zerobounce": "/v2"}[vendor]
    key_env = {"millionverifier": "MV_KEY", "neverbounce": "NB_KEY", "zerobounce": "ZB_KEY"}[vendor]
    return make_verifier(vendor, key_env, base_url=fake.base + suffix, env=env, sleep=clock.sleep, **kw)


@pytest.fixture
def fakes(mv, nb, zb):
    return {"millionverifier": mv, "neverbounce": nb, "zerobounce": zb}


# ---- the mapping, one test per vendor, every documented word -------------------------------------------------------------------------------
@pytest.mark.parametrize("word,verdict", sorted(millionverifier.RESULT_TO_VERDICT.items()))
def test_millionverifier_result_words_map_as_documented(mv, env, clock, word, verdict):
    mv.world["a@x.com"] = {"result": word}
    got = client("millionverifier", mv, env, clock).verify("a@x.com")
    assert (got.verdict, got.vendor_result, got.mapped) == (verdict, word, True)


@pytest.mark.parametrize("word,verdict", sorted(neverbounce.RESULT_TO_VERDICT.items()))
def test_neverbounce_result_words_map_as_documented(nb, env, clock, word, verdict):
    nb.world["a@x.com"] = {"result": word}
    got = client("neverbounce", nb, env, clock).verify("a@x.com")
    assert (got.verdict, got.vendor_result, got.mapped) == (verdict, word, True)


@pytest.mark.parametrize("status,verdict", sorted(zerobounce.STATUS_TO_VERDICT.items()))
def test_zerobounce_status_words_map_as_documented(zb, env, clock, status, verdict):
    zb.world["a@x.com"] = {"status": status, "sub_status": ""}
    got = client("zerobounce", zb, env, clock).verify("a@x.com")
    assert (got.verdict, got.vendor_result) == (verdict, status)


def test_every_zerobounce_status_and_sub_status_row_of_the_vendor_page_maps_to_the_page_what_to_do_column():
    rows = json.loads((CONTRACTS / "zerobounce" / "status_codes.doc.json").read_text(encoding="utf-8"))["rows"]
    assert len(rows) >= 30
    for row in rows:
        got = zerobounce.parse_single({"status": row["status"], "sub_status": row["sub_status"]}, "a@x.com")
        assert got.verdict == row["expected_verdict"], (row["status"], row["sub_status"], row["what_to_do"])


def test_a_word_with_no_row_is_unknown_and_flagged_unmapped_never_valid():
    assert millionverifier.parse_single({"result": "brand_new"}, "a@x.com").verdict == "unknown"
    assert millionverifier.parse_single({"result": "brand_new"}, "a@x.com").mapped is False
    assert neverbounce.parse_single({"status": "success", "result": "brand_new"}, "a@x.com").mapped is False
    assert zerobounce.parse_single({"status": "brand_new"}, "a@x.com").verdict == "unknown"


def test_every_verdict_any_vendor_can_return_is_one_of_the_four():
    produced = set(millionverifier.RESULT_TO_VERDICT.values()) | set(neverbounce.RESULT_TO_VERDICT.values()) | set(zerobounce.STATUS_TO_VERDICT.values()) | set(zerobounce.SUB_STATUS_OVERRIDE.values())
    assert produced == set(VERDICTS)


# ---- the vendor pages' own examples parse -------------------------------------------------------------------------------------------------
def test_the_documented_example_answers_parse():
    mv_body = json.loads((CONTRACTS / "millionverifier" / "single_response.doc.json").read_text(encoding="utf-8"))
    got = millionverifier.parse_single(mv_body, "bademail@gmal.com")
    assert (got.verdict, got.suggestion) == ("invalid", "bademail@gmail.com")
    nb_body = json.loads((CONTRACTS / "neverbounce" / "single_check.doc.json").read_text(encoding="utf-8"))
    got = neverbounce.parse_single(nb_body, "a@x.com")
    assert got.verdict == "risky" and set(got.flags) == {"role_account", "accepts_all"}
    zb_body = json.loads((CONTRACTS / "zerobounce" / "validate.doc.json").read_text(encoding="utf-8"))
    assert zerobounce.parse_single(zb_body, "valid@example.com").verdict == "valid"


def test_the_documented_error_examples_are_errors_not_verdicts():
    with pytest.raises(VendorError) as exc:
        millionverifier.parse_single(json.loads((CONTRACTS / "millionverifier" / "error_invalid_key.doc.json").read_text(encoding="utf-8")), "a@x.com")
    assert exc.value.kind == "auth"
    with pytest.raises(VendorError) as exc:
        neverbounce.parse_single(json.loads((CONTRACTS / "neverbounce" / "error_missing_key.doc.json").read_text(encoding="utf-8")), "a@x.com")
    assert exc.value.kind == "bad_request"


# ---- the clients against the stand-ins --------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("vendor", sorted(VENDORS))
def test_a_valid_address_is_valid_on_every_vendor_through_the_one_interface(fakes, env, clock, vendor):
    got = client(vendor, fakes[vendor], env, clock).verify("ann@acme.com")
    assert got.verdict == "valid" and got.email == "ann@acme.com" and got.vendor == vendor
    assert fakes[vendor].effects == 1


@pytest.mark.parametrize("vendor", sorted(VENDORS))
def test_a_wrong_key_is_an_auth_error_and_a_batch_stops_at_the_first_one(fakes, env, clock, vendor):
    bad = dict(env, MV_KEY="wrong-key-value", NB_KEY="wrong-key-value", ZB_KEY="wrong-key-value")
    c = client(vendor, fakes[vendor], bad, clock)
    with pytest.raises(VendorError) as exc:
        c.verify("a@x.com")
    assert exc.value.kind == "auth"
    fakes[vendor].requests.clear()
    with pytest.raises(VendorError):
        verify_many(c, ["a@x.com", "b@x.com", "c@x.com"])
    assert len(fakes[vendor].calls()) == 1, "an auth failure must not be retried address by address"


def test_a_plus_in_an_address_travels_as_percent_2b_on_every_vendor(fakes, env, clock):
    for vendor in VENDORS:
        client(vendor, fakes[vendor], env, clock).verify("jane+promo@acme.com")
        sent = [r for r in fakes[vendor].calls() if "email" in r["query"]]
        assert sent[-1]["query"]["email"] == ["jane+promo@acme.com"], vendor  # a raw plus would arrive as a space


def test_millionverifier_sends_its_documented_parameters_and_range_checks_the_timeout(mv, env, clock):
    client("millionverifier", mv, env, clock, timeout_s=7).verify("a@x.com")
    q = mv.calls("/api/v3/")[0]["query"]
    assert q["api"] == [MV_KEY] and q["email"] == ["a@x.com"] and q["timeout"] == ["7"]
    for bad in (1, 61):
        with pytest.raises(ValueError, match="between 2 and 60"):
            client("millionverifier", mv, env, clock, timeout_s=bad)


def test_zerobounce_sends_api_key_email_and_an_empty_ip_address(zb, env, clock):
    client("zerobounce", zb, env, clock).verify("a@x.com")
    q = zb.calls("/v2/validate")[0]["query"]
    assert q["api_key"] == [ZB_KEY] and q["ip_address"] == [""]


def test_credits_each_vendor_as_documented_and_neverbounce_says_it_has_none(fakes, env, clock):
    assert client("millionverifier", fakes["millionverifier"], env, clock).credits() == 12345
    assert client("zerobounce", fakes["zerobounce"], env, clock).credits() == 12345
    assert client("neverbounce", fakes["neverbounce"], env, clock).credits() is None
    bad = dict(env, ZB_KEY="wrong-key-value")
    with pytest.raises(VendorError) as exc:
        client("zerobounce", fakes["zerobounce"], bad, clock).credits()
    assert exc.value.kind == "auth"  # the documented Credits -1


def test_out_of_credits_is_a_credits_error_and_stops_a_batch(mv, zb, env, clock):
    mv.queue("insufficient_credits")
    with pytest.raises(VendorError) as exc:
        client("millionverifier", mv, env, clock).verify("a@x.com")
    assert exc.value.kind == "credits"
    zb.queue("no_credits")
    with pytest.raises(VendorError) as exc:
        verify_many(client("zerobounce", zb, env, clock), ["a@x.com", "b@x.com"])
    assert exc.value.kind == "credits" and len(zb.calls("/v2/validate")) == 1


# ---- rate limits and outages -----------------------------------------------------------------------------------------------------------------
def test_a_429_is_waited_out_and_the_call_then_succeeds(mv, env, clock):
    mv.queue("429", "ok")
    assert client("millionverifier", mv, env, clock).verify("a@x.com").verdict == "valid"
    assert clock.sleeps == [1.0]


def test_a_retry_after_header_is_obeyed(mv, env, clock):
    mv.queue("429_retry_after", "ok")
    client("millionverifier", mv, env, clock).verify("a@x.com")
    assert clock.sleeps == [3.0]


def test_zerobounce_waits_its_documented_one_minute_block_when_the_429_names_no_time(zb, env, clock):
    zb.queue("429", "ok")
    assert client("zerobounce", zb, env, clock).verify("a@x.com").verdict == "valid"
    assert clock.sleeps == [60.0]


def test_neverbounce_throttle_arrives_as_a_200_and_is_waited_out(nb, env, clock):
    nb.queue("throttle", "ok")
    assert client("neverbounce", nb, env, clock).verify("a@x.com").verdict == "valid"
    assert clock.sleeps == [1.0] and len(nb.calls()) == 2


def test_a_limit_that_never_lifts_ends_in_rate_limited_after_a_bounded_number_of_tries(mv, nb, env, clock):
    mv.mode = "429"
    with pytest.raises(VendorError) as exc:
        client("millionverifier", mv, env, clock).verify("a@x.com")
    assert exc.value.kind == "rate_limited" and len(mv.calls()) == 4 and clock.sleeps == [1.0, 2.0, 4.0]
    nb.mode = "throttle"
    with pytest.raises(VendorError) as exc:
        client("neverbounce", nb, env, clock).verify("a@x.com")
    assert exc.value.kind == "rate_limited" and len(nb.calls()) == 4


def test_a_wait_longer_than_the_cap_is_refused_not_slept(mv, env, clock):
    mv.queue("429_retry_after")
    with pytest.raises(VendorError) as exc:
        client("millionverifier", mv, env, clock, max_wait_s=2.0).verify("a@x.com")
    assert exc.value.kind == "rate_limited" and clock.sleeps == []


def test_a_server_error_is_retried_and_a_page_that_is_not_json_is_not(mv, env, clock):
    mv.queue("500", "500", "ok")
    assert client("millionverifier", mv, env, clock).verify("a@x.com").verdict == "valid"
    assert clock.sleeps == [1.0, 2.0]
    mv.reset()
    mv.queue("garbage")
    with pytest.raises(VendorError) as exc:
        client("millionverifier", mv, env, clock).verify("a@x.com")
    assert exc.value.kind == "bad_response" and len(mv.calls()) == 1


def test_a_closed_port_is_a_transport_error_whose_text_holds_no_url_and_no_key(env, clock):
    c = make_verifier("millionverifier", "MV_KEY", base_url="http://127.0.0.1:9", env=env, sleep=clock.sleep, max_tries=1)
    with pytest.raises(VendorError) as exc:
        c.verify("a@x.com")
    text = str(exc.value) + repr(exc.value) + repr(c)
    assert exc.value.kind == "transport"
    assert MV_KEY not in text and "127.0.0.1" not in str(exc.value) and "api=" not in text


@pytest.mark.parametrize("seed", range(60))
def test_property_the_retry_loop_matches_a_model_for_any_sequence_of_answers(mv, env, clock, seed):
    rng = random.Random(seed)
    script = [rng.choice(["ok", "429", "429_retry_after", "500", "garbage"]) for _ in range(rng.randint(1, 6))]
    mv.queue(*script)
    outcome, expected_sleeps, expected_calls = None, [], 0
    for attempt in range(4):
        word = script[attempt] if attempt < len(script) else "ok"
        expected_calls += 1
        if word == "ok":
            outcome = "valid"
            break
        if word == "garbage":
            outcome = "bad_response"
            break
        last = attempt == 3
        if word == "429_retry_after":
            wait = 3.0
        else:
            wait = float(2**attempt)
        if last:
            outcome = "rate_limited" if word.startswith("429") else "server"
            break
        expected_sleeps.append(wait)
    try:
        got = client("millionverifier", mv, env, clock).verify("a@x.com").verdict
    except VendorError as exc:
        got = exc.kind
    assert got == outcome and clock.sleeps == expected_sleeps and len(mv.calls()) == expected_calls


# ---- the key: only from the named environment variable, never in a message -----------------------------------------------------------------
def test_the_key_is_read_only_from_the_environment_variable_the_config_names(monkeypatch, mv, clock):
    monkeypatch.delenv("SOME_KEY_NAME", raising=False)
    with pytest.raises(ConfigError) as exc:
        make_verifier("millionverifier", "SOME_KEY_NAME", base_url=mv.base)
    assert "SOME_KEY_NAME" in str(exc.value)
    monkeypatch.setenv("SOME_KEY_NAME", MV_KEY)
    assert make_verifier("millionverifier", "SOME_KEY_NAME", base_url=mv.base, sleep=clock.sleep).verify("a@x.com").verdict == "valid"
    monkeypatch.setenv("SOME_KEY_NAME", "   ")
    with pytest.raises(ConfigError):
        make_verifier("millionverifier", "SOME_KEY_NAME", base_url=mv.base)


def test_an_unknown_vendor_is_refused_with_the_list(env):
    with pytest.raises(ConfigError, match="millionverifier, neverbounce, zerobounce"):
        make_verifier("bouncer", "MV_KEY", env=env)
    with pytest.raises(ConfigError, match="OUTBOUND_LIVE"):
        make_verifier("millionverifier", "MV_KEY", env=env)  # the default base url is the real vendor, so it needs the live switch


def test_a_key_read_from_the_environment_is_masked_in_every_log_line_and_in_urls(env, caplog):
    redact.install()
    make_verifier("zerobounce", "ZB_KEY", env=env, live=True)
    with caplog.at_level(logging.INFO):
        logging.getLogger("outbound.test").warning("calling https://api.zerobounce.net/v2/validate?api_key=%s&email=a@x.com", ZB_KEY)
        try:
            raise RuntimeError(f"boom {ZB_KEY}")
        except RuntimeError:
            logging.getLogger("outbound.test").exception("failed")
    assert ZB_KEY not in caplog.text and "***" in caplog.text
    assert redact.mask(f"x api={MV_KEY} y") == "x api=*** y"
    assert redact.mask("Authorization: Bearer abc.def-123") == "Authorization: Bearer ***"


def test_a_base_url_off_this_machine_needs_the_live_switch_and_https():
    with pytest.raises(ConfigError, match="OUTBOUND_LIVE"):
        check_base_url("https://api.example.com", False, "x")
    with pytest.raises(ConfigError, match="https"):
        check_base_url("http://api.example.com", True, "x")
    assert check_base_url("https://api.example.com/", True, "x") == "https://api.example.com"
    assert check_base_url("http://127.0.0.1:8000/", False, "x") == "http://127.0.0.1:8000"
    with pytest.raises(ConfigError):
        check_base_url("ftp://127.0.0.1", False, "x")


# ---- verify_many --------------------------------------------------------------------------------------------------------------------------------
def test_verify_many_counts_verdicts_and_records_an_address_that_failed_without_losing_the_rest(mv, env, clock):
    mv.world.update({"b@x.com": {"result": "invalid"}, "c@x.com": {"result": "catch_all"}, "d@x.com": {"result": "unknown"}})
    out = verify_many(client("millionverifier", mv, env, clock), ["a@x.com", "b@x.com", "c@x.com", "d@x.com"])
    assert out.counts() == {"valid": 1, "invalid": 1, "risky": 1, "unknown": 1} and out.errors == []
    mv.world["e@x.com"] = {"result": "ok"}
    mv.queue("garbage")
    out = verify_many(client("millionverifier", mv, env, clock), ["e@x.com", "a@x.com"])
    assert out.errors == [("e@x.com", "bad_response")] and [v.email for v in out.verdicts] == ["a@x.com"]


def test_a_list_over_the_single_call_cap_is_refused_whole_and_nothing_is_sent(mv, env, clock):
    with pytest.raises(ConfigError, match="bulk"):
        verify_many(client("millionverifier", mv, env, clock), [f"u{i}@x.com" for i in range(201)])
    assert mv.calls() == []
    assert len(verify_many(client("millionverifier", mv, env, clock), [f"u{i}@x.com" for i in range(5)], single_call_cap=5).verdicts) == 5
