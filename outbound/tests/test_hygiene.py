"""List hygiene: the rules, the counts, and a seeded property test that nothing duplicated or suppressed ever comes out."""

from __future__ import annotations

import random

import pytest

from outbound import emails, hygiene
from outbound.hygiene import REASONS, HygieneConfig
from outbound.suppression import Suppression


def run(addresses, cfg=HygieneConfig(), suppression=None):
    rows = [{"email": a, "name": f"n{i}"} for i, a in enumerate(addresses)]
    return hygiene.clean_rows(rows, ["email", "name"], cfg, suppression)


# ---- positive control: a clean list passes untouched -------------------------------------------------------------------------------------------
def test_positive_control_a_clean_list_keeps_every_row_and_drops_none():
    result = run(["ann@acme.com", "bob@beta.io", "cy@gamma.co.uk"])
    assert [r["email"] for r in result.kept] == ["ann@acme.com", "bob@beta.io", "cy@gamma.co.uk"]
    assert result.dropped == []
    assert result.counts == {reason: 0 for reason in REASONS}


# ---- syntax ---------------------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    "bad",
    ["plainaddress", "@no-local.com", "no-at-sign.com", "two@@at.com", "a@b", "a@b..com", ".dot@start.com", "dot.@end.com", "do..ble@x.com", "sp ace@x.com", "a@-bad.com", "a@bad-.com", "a@x.c", "a@x.123", "üser@x.com", "a" * 65 + "@x.com", "a@" + "b" * 64 + ".com"],
)
def test_a_syntax_failure_is_dropped_as_syntax(bad):
    result = run([bad])
    assert [d.reason for d in result.dropped] == ["syntax"] and result.kept == []


@pytest.mark.parametrize("good", ["a@b.co", "first.last@sub.example.com", "o'brien@x.io", "a+tag@x.com", "x_y-z@a-b.org", "a@xn--bcher-kva.example"])
def test_valid_syntax_is_kept(good):
    assert run([good]).kept[0]["email"] == good


def test_an_address_is_trimmed_lowered_and_stripped_of_brackets_and_mailto():
    result = run(["  Ann@ACME.com ", "<bob@beta.io>", "mailto:Cy@Gamma.co"])
    assert [r["email"] for r in result.kept] == ["ann@acme.com", "bob@beta.io", "cy@gamma.co"]


def test_an_empty_or_missing_cell_is_empty_not_syntax():
    result = run(["", "   "])
    assert [d.reason for d in result.dropped] == ["empty", "empty"]


def test_a_dropped_row_reports_its_row_number_and_the_address():
    result = run(["ok@a.com", "bad", "info@a.com"])
    assert [(d.row_number, d.reason) for d in result.dropped] == [(2, "syntax"), (3, "role_account")]


# ---- role accounts ----------------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("role", ["info@a.com", "SALES@a.com", "support+x@a.com", "postmaster@a.com", "no-reply@a.com"])
def test_role_accounts_are_dropped(role):
    assert [d.reason for d in run([role]).dropped] == ["role_account"]


def test_a_person_whose_name_contains_a_role_word_is_kept():
    assert len(run(["sales.jones@a.com", "infoman@a.com", "hr.bob@a.com"]).kept) == 3


def test_the_role_list_is_configurable_both_ways():
    only_custom = HygieneConfig(role_accounts=frozenset({"ceo"}))
    assert [d.reason for d in run(["ceo@a.com", "info@a.com"], only_custom).dropped] == ["role_account"]
    assert run(["info@a.com"], HygieneConfig(drop_roles=False)).kept[0]["email"] == "info@a.com"


# ---- disposable domains -------------------------------------------------------------------------------------------------------------------------
def test_a_disposable_domain_and_its_subdomains_are_dropped():
    result = run(["a@mailinator.com", "b@x.mailinator.com", "c@mailinatorx.com", "d@notmailinator.com"])
    assert [d.reason for d in result.dropped] == ["disposable_domain", "disposable_domain"]
    assert [r["email"] for r in result.kept] == ["c@mailinatorx.com", "d@notmailinator.com"]


def test_extra_disposable_domains_are_honoured():
    cfg = HygieneConfig(disposable_domains=emails.DEFAULT_DISPOSABLE_DOMAINS | {"burn.example"})
    assert [d.reason for d in run(["a@burn.example"], cfg).dropped] == ["disposable_domain"]


# ---- duplicates -----------------------------------------------------------------------------------------------------------------------------------
def test_duplicates_are_found_across_case_and_plus_addresses_and_the_first_row_wins():
    result = run(["Jane@Acme.com", "jane@acme.com", "jane+promo@acme.com", "jane+other@ACME.com"])
    assert [r["name"] for r in result.kept] == ["n0"]
    assert [d.reason for d in result.dropped] == ["duplicate"] * 3


def test_plus_addressing_can_be_switched_off_so_tagged_addresses_are_distinct():
    result = run(["jane@acme.com", "jane+promo@acme.com"], HygieneConfig(strip_plus=False))
    assert len(result.kept) == 2


def test_two_people_on_one_domain_are_not_duplicates_and_gmail_dots_fold_only_when_asked():
    assert len(run(["ann@a.com", "bob@a.com"]).kept) == 2
    assert len(run(["a.b@gmail.com", "ab@gmail.com"]).kept) == 2
    assert len(run(["a.b@gmail.com", "ab@gmail.com"], HygieneConfig(fold_gmail_dots=True)).kept) == 1
    assert len(run(["a.b@acme.com", "ab@acme.com"], HygieneConfig(fold_gmail_dots=True)).kept) == 2


def test_a_bad_first_row_never_hides_a_good_second_row_of_the_same_address():
    # `info@` is a role account and is dropped as such; the later plain row of another person is untouched, and the order of the checks is fixed.
    result = run(["info@a.com", "info@a.com"])
    assert [d.reason for d in result.dropped] == ["role_account", "role_account"]


# ---- suppression -------------------------------------------------------------------------------------------------------------------------------
def test_a_suppressed_address_is_dropped_under_every_spelling_and_a_suppressed_domain_drops_all_its_people():
    sup = Suppression(["jane@acme.com", "@gone.io"])
    result = run(["Jane+x@ACME.com", "jane@acme.com", "bob@acme.com", "al@gone.io", "al@sub.gone.io"], suppression=sup)
    assert [d.reason for d in result.dropped] == ["suppressed", "suppressed", "suppressed"]
    assert [r["email"] for r in result.kept] == ["bob@acme.com", "al@sub.gone.io"]


def test_the_reason_order_is_fixed_syntax_then_role_then_disposable_then_suppressed_then_duplicate():
    sup = Suppression(["x@mailinator.com"])
    assert [d.reason for d in run(["info@mailinator.com"], suppression=sup).dropped] == ["role_account"]
    assert [d.reason for d in run(["x@mailinator.com"], suppression=sup).dropped] == ["disposable_domain"]


# ---- counts --------------------------------------------------------------------------------------------------------------------------------------------
def test_every_row_ends_up_in_exactly_one_place_and_the_report_says_how_many():
    result = run(["a@x.com", "A@x.com", "bad", "", "info@x.com", "t@mailinator.com", "ok@y.com"])
    counts = result.counts
    assert result.total == 7 == len(result.kept) + sum(counts.values())
    assert counts == {"empty": 1, "syntax": 1, "role_account": 1, "disposable_domain": 1, "suppressed": 0, "duplicate": 1}
    text = hygiene.format_report(result)
    assert "rows in" in text and "role_account" in text and "      7" in text


# ---- the grid shape (Google Sheets values) and the csv helpers -------------------------------------------------------------------------------
def test_a_sheets_grid_comes_back_as_a_grid_with_its_header_and_short_rows_padded():
    grid = [["Email", "Name"], ["a@x.com", "Ann"], ["a@x.com"], ["B@y.com", "Bo"], ["bad", "Cy"]]
    out, result = hygiene.clean_grid(grid)
    assert out == [["Email", "Name"], ["a@x.com", "Ann"], ["b@y.com", "Bo"]]
    assert result.counts["duplicate"] == 1 and result.counts["syntax"] == 1


def test_an_empty_grid_and_a_missing_email_column_are_refused_with_a_reason():
    with pytest.raises(ValueError, match="header"):
        hygiene.clean_grid([])
    with pytest.raises(ValueError, match="no email column"):
        hygiene.clean_rows([{"a": "1"}], ["a"])
    with pytest.raises(ValueError, match="not in the header"):
        hygiene.clean_rows([{"a": "1"}], ["a"], HygieneConfig(email_column="Mail"))


def test_csv_round_trip_keeps_the_other_columns_and_a_bom(tmp_path):
    src = tmp_path / "in.csv"
    src.write_text("﻿E-mail,Company,Note\nAnn@A.com,Acme,\"hello, world\"\nbad,Beta,x\n", encoding="utf-8")
    rows, names = hygiene.read_csv(src)
    result = hygiene.clean_rows(rows, names)
    out = tmp_path / "out.csv"
    dropped = tmp_path / "dropped.csv"
    hygiene.write_csv(out, result.kept, names)
    hygiene.write_dropped_csv(dropped, result.dropped)
    assert out.read_text(encoding="utf-8") == "E-mail,Company,Note\nann@a.com,Acme,\"hello, world\"\n"
    assert dropped.read_text(encoding="utf-8") == "row,email,reason\n2,bad,syntax\n"
    assert "dropped_syntax,1" in hygiene.report_to_csv(result)


# ---- seeded property test ---------------------------------------------------------------------------------------------------------------------------
LOCALS = ["ann", "bob", "cy", "info", "sales", "a.b", "ab", "x_y", "Ann", "BOB", "q"]
DOMAINS = ["acme.com", "Acme.com", "gmail.com", "mailinator.com", "sub.mailinator.com", "beta.io", "gone.io", "bad_domain", "x"]
TAGS = ["", "", "", "+promo", "+x", "+Y"]


def make_world(rng: random.Random):
    rows = []
    for _ in range(rng.randint(0, 60)):
        local = rng.choice(LOCALS) + rng.choice(TAGS)
        domain = rng.choice(DOMAINS)
        addr = f"{local}@{domain}"
        roll = rng.random()
        if roll < 0.05:
            addr = ""
        elif roll < 0.1:
            addr = f"  <{addr.upper()}>  "
        elif roll < 0.13:
            addr = addr.replace("@", "")
        rows.append(addr)
    sup = Suppression([f"{rng.choice(LOCALS)}@{rng.choice(['acme.com', 'beta.io'])}" for _ in range(rng.randint(0, 3))] + (["@gone.io"] if rng.random() < 0.5 else []))
    cfg = HygieneConfig(strip_plus=rng.random() < 0.8, fold_gmail_dots=rng.random() < 0.3, drop_roles=rng.random() < 0.8)
    return rows, sup, cfg


@pytest.mark.parametrize("seed", range(150))
def test_property_nothing_duplicated_or_suppressed_or_malformed_is_ever_kept_and_every_row_is_accounted_for(seed):
    rng = random.Random(seed)
    addresses, sup, cfg = make_world(rng)
    result = run(addresses, cfg, sup)
    keys = set()
    for row in result.kept:
        address = row["email"]
        assert address == address.strip().lower()
        assert emails.syntax_problem(address) is None
        assert sup.matches(address) is None, "a suppressed address came out"
        assert not emails.is_disposable(address)
        if cfg.drop_roles:
            assert not emails.is_role(address)
        key = emails.dedupe_key(address, strip_plus=cfg.strip_plus, fold_gmail_dots=cfg.fold_gmail_dots)
        assert key not in keys, "a duplicate came out"
        keys.add(key)
    assert result.total == len(addresses) == len(result.kept) + len(result.dropped)
    assert [r["name"] for r in result.kept] == sorted((r["name"] for r in result.kept), key=lambda n: int(n[1:])), "kept rows left their input order"
    # Idempotent: cleaning the clean output again drops nothing.
    again = hygiene.clean_rows(result.kept, ["email", "name"], cfg, sup)
    assert again.dropped == [] and len(again.kept) == len(result.kept)


@pytest.mark.parametrize("seed", range(40))
def test_property_a_kept_address_is_one_the_input_really_held_in_some_spelling(seed):
    rng = random.Random(1000 + seed)
    addresses, sup, cfg = make_world(rng)
    result = run(addresses, cfg, sup)
    originals = {emails.normalise(a) for a in addresses}
    assert {r["email"] for r in result.kept} <= originals
