"""SPF, DKIM, DMARC and MX rules over a saved zone, with the SPF lookup count at its boundary."""

from __future__ import annotations

import random

import pytest

from outbound import dns_check as d


def zone(**extra):
    """A healthy cold email domain."""
    records = {
        "acme.com|TXT": ['"v=spf1 include:_spf.google.com -all"'],
        "_spf.google.com|TXT": ['"v=spf1 ip4:35.190.247.0/24 -all"'],
        "google._domainkey.acme.com|TXT": ['"v=DKIM1; k=rsa; p=MIGfMA0GCSqGSIb3DQEBAQUAA4GN"'],
        "_dmarc.acme.com|TXT": ['"v=DMARC1; p=quarantine; rua=mailto:dmarc@acme.com"'],
        "acme.com|MX": ["10 aspmx.l.google.com."],
        "aspmx.l.google.com|A": ["142.250.1.26"],
    }
    records.update(extra)
    return records


def codes(records, **kw):
    return [f.code for f in d.check_domain("acme.com", d.dict_query(records), **kw)]


def test_positive_control_a_healthy_domain_has_no_findings():
    assert codes(zone()) == []


# ---- SPF ----------------------------------------------------------------------------------------------------------------------------------------------
def test_no_spf_and_two_spf_records_fail():
    assert d.check_spf("acme.com", d.dict_query({}))[0].code == "SPF_MISSING"
    two = zone(**{"acme.com|TXT": ['"v=spf1 -all"', '"v=spf1 ~all"']})
    assert [f.code for f in d.check_spf("acme.com", d.dict_query(two))] == ["SPF_MULTIPLE"]


@pytest.mark.parametrize("end,bad", [("-all", False), ("~all", False), ("+all", True), ("?all", True), ("all", True), ("ip4:1.2.3.4", True)])
def test_the_spf_ending_must_be_minus_all_or_tilde_all(end, bad):
    z = zone(**{"acme.com|TXT": [f'"v=spf1 include:_spf.google.com {end}"']})
    assert ("SPF_ENDS" in codes(z)) is bad


def test_a_redirect_stands_in_for_an_ending():
    z = zone(**{"acme.com|TXT": ['"v=spf1 redirect=_spf.google.com"']})
    assert "SPF_ENDS" not in codes(z)


def spf_with_includes(n):
    includes = " ".join(f"include:i{k}.net" for k in range(n))
    records = zone(**{"acme.com|TXT": [f'"v=spf1 {includes} -all"']})
    for k in range(n):
        records[f"i{k}.net|TXT"] = ['"v=spf1 ip4:1.1.1.1 -all"']
    return records


def test_ten_lookups_pass_and_eleven_fail_at_the_documented_limit():
    assert "SPF_LOOKUPS" not in codes(spf_with_includes(10))
    assert "SPF_LOOKUPS" in codes(spf_with_includes(11))


def test_lookups_are_counted_through_nested_includes_and_by_term_kind():
    z = zone(
        **{
            "acme.com|TXT": ['"v=spf1 a mx include:a.net -all"'],
            "a.net|TXT": ['"v=spf1 include:b.net exists:%{i}.x.net ptr -all"'],
            "b.net|TXT": ['"v=spf1 mx a:mail.b.net ip4:1.1.1.1 -all"'],
        }
    )
    record = d.spf_records(d.dict_query(z), "acme.com")[0]
    # acme: a, mx, include = 3; a.net: include, exists, ptr = 3; b.net: mx, a = 2
    assert d.count_spf_lookups(d.dict_query(z), "acme.com", record) == 8


def test_ip_terms_do_not_count_and_a_loop_does_not_hang():
    z = zone(**{"acme.com|TXT": ['"v=spf1 ip4:1.1.1.1 ip6:::1 include:acme.com include:x.net -all"'], "x.net|TXT": ['"v=spf1 include:acme.com -all"']})
    assert d.count_spf_lookups(d.dict_query(z), "acme.com", d.spf_records(d.dict_query(z), "acme.com")[0]) == 3


def test_a_long_txt_split_in_two_strings_is_joined_before_it_is_read():
    z = zone(**{"acme.com|TXT": ['"v=spf1 include:_spf.goo" "gle.com -all"']})
    assert codes(z) == []


@pytest.mark.parametrize("seed", range(40))
def test_property_the_spf_lookup_verdict_matches_the_count_for_any_mix_of_terms(seed):
    rng = random.Random(seed)
    terms, expected = [], 0
    records = {}
    for k in range(rng.randint(0, 14)):
        kind = rng.choice(["include", "a", "mx", "ip4", "exists", "ptr"])
        if kind == "include":
            terms.append(f"include:n{k}.net")
            records[f"n{k}.net|TXT"] = ['"v=spf1 -all"']
            expected += 1
        elif kind == "ip4":
            terms.append("ip4:10.0.0.1")
        elif kind == "exists":
            terms.append(f"exists:e{k}.net")
            expected += 1
        else:
            terms.append(kind)
            expected += 1
    z = zone(**{"acme.com|TXT": ['"v=spf1 ' + " ".join(terms) + ' -all"'], **records})
    q = d.dict_query(z)
    assert d.count_spf_lookups(q, "acme.com", d.spf_records(q, "acme.com")[0]) == expected
    assert ("SPF_LOOKUPS" in codes(z)) is (expected > 10)


# ---- DKIM ---------------------------------------------------------------------------------------------------------------------------------------------
def test_dkim_is_found_under_any_selector_tried_and_a_missing_one_fails():
    z = zone()
    assert d.check_dkim("acme.com", d.dict_query(z), ("selector1", "google")) == []
    assert [f.code for f in d.check_dkim("acme.com", d.dict_query(z), ("selector1",))] == ["DKIM_MISSING"]
    assert [f.code for f in d.check_dkim("acme.com", d.dict_query(z), ())] == ["DKIM_NO_SELECTORS"]


def test_a_revoked_key_with_an_empty_p_fails_as_no_key_and_a_key_behind_a_cname_is_found():
    revoked = zone(**{"google._domainkey.acme.com|TXT": ['"v=DKIM1; k=rsa; p="']})
    assert "DKIM_NO_KEY" in codes(revoked)
    cname = zone()
    del cname["google._domainkey.acme.com|TXT"]
    cname["google._domainkey.acme.com|CNAME"] = ["acme.dkim.sender.net."]
    cname["acme.dkim.sender.net|TXT"] = ['"v=DKIM1; k=rsa; p=ABCDEF"']
    assert codes(cname) == []


# ---- DMARC --------------------------------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    "record,expected",
    [
        ('"v=DMARC1; p=reject; rua=mailto:a@acme.com"', []),
        ('"v=DMARC1; p=none; rua=mailto:a@acme.com"', ["DMARC_P_NONE"]),
        ('"v=DMARC1; p=reject"', ["DMARC_NO_RUA"]),
        ('"v=DMARC1; rua=mailto:a@acme.com"', ["DMARC_NO_POLICY"]),
        ('"v=DMARC1; p=maybe; rua=mailto:a@acme.com"', ["DMARC_NO_POLICY"]),
        ('"v=DMARC1; p=quarantine; rua=https://x.example"', ["DMARC_NO_RUA"]),
    ],
)
def test_dmarc_needs_a_valid_policy_and_a_mailto_rua(record, expected):
    z = zone(**{"_dmarc.acme.com|TXT": [record]})
    assert codes(z) == expected


def test_dmarc_missing_or_doubled_fails():
    z = zone()
    del z["_dmarc.acme.com|TXT"]
    assert codes(z) == ["DMARC_MISSING"]
    two = zone(**{"_dmarc.acme.com|TXT": ['"v=DMARC1; p=none; rua=mailto:a@x.com"', '"v=DMARC1; p=reject; rua=mailto:a@x.com"']})
    assert codes(two) == ["DMARC_MULTIPLE"]


def test_the_p_none_finding_is_only_a_warning_and_the_others_fail():
    z = zone(**{"_dmarc.acme.com|TXT": ['"v=DMARC1; p=none; rua=mailto:a@acme.com"']})
    assert [(f.code, f.severity) for f in d.check_domain("acme.com", d.dict_query(z))] == [("DMARC_P_NONE", "warn")]


# ---- MX -----------------------------------------------------------------------------------------------------------------------------------------------
def test_mx_is_needed_and_its_target_must_resolve_even_through_a_cname():
    z = zone()
    del z["acme.com|MX"]
    assert codes(z) == ["MX_MISSING"]
    z = zone(**{"aspmx.l.google.com|A": []})
    assert codes(z) == ["MX_NO_ADDRESS"]
    z = zone(**{"aspmx.l.google.com|A": [], "aspmx.l.google.com|CNAME": ["real.mail.net."], "real.mail.net|AAAA": ["2001:db8::1"]})
    assert codes(z) == []


def test_a_domain_is_trimmed_lowered_and_a_missing_name_yields_every_failure():
    assert [f.code for f in d.check_domain("  ACME.com. ", d.dict_query(zone()))] == []
    assert codes({}) == ["SPF_MISSING", "DKIM_MISSING", "DMARC_MISSING", "MX_MISSING"]


def test_the_lookup_limit_is_configurable():
    assert "SPF_LOOKUPS" in codes(spf_with_includes(4), spf_limit=3)
    assert "SPF_LOOKUPS" not in codes(spf_with_includes(3), spf_limit=3)
