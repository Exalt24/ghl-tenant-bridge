"""The document and the code must agree: the verdict tables, the commands, the sources and the way integrations are described."""

from __future__ import annotations

import argparse
import re
import shlex
from pathlib import Path

from outbound.cli import build_parser
from outbound.verify import millionverifier, neverbounce, zerobounce

OUTBOUND = Path(__file__).resolve().parent.parent
DOC = OUTBOUND.parent / "docs" / "cold-email-ops.md"
TEXT = DOC.read_text(encoding="utf-8")
README = (OUTBOUND / "README.md").read_text(encoding="utf-8") if (OUTBOUND / "README.md").exists() else ""
VENDORS = ("millionverifier", "neverbounce", "zerobounce", "instantly", "highlevel", "hunter", "smartlead", "acquisity", "sendgrid")
READ_ON = {"hunter": "2026-12-15", "smartlead": "2026-12-19", "acquisity": "2026-12-19", "sendgrid": "2026-12-29"}


def table_after(marker: str) -> list[list[str]]:
    start = TEXT.index(f"<!-- mapping:{marker} -->")
    rows = []
    for line in TEXT[start:].splitlines()[1:]:
        if not line.startswith("|"):
            if rows:
                break
            continue
        cells = [c.strip().strip("`") for c in line.strip("|").split("|")]
        if set("".join(cells)) <= set("-: "):
            continue
        rows.append(cells)
    return rows[1:]  # without the header


def test_the_verdict_tables_in_the_document_are_the_mappings_in_the_code():
    assert dict(table_after("millionverifier")) == millionverifier.RESULT_TO_VERDICT
    assert dict(table_after("neverbounce")) == neverbounce.RESULT_TO_VERDICT
    assert dict(table_after("zerobounce")) == zerobounce.STATUS_TO_VERDICT
    assert {(s, sub): v for s, sub, v in table_after("zerobounce-sub")} == zerobounce.SUB_STATUS_OVERRIDE


def subparsers():
    parser = build_parser()
    action = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction))
    return parser, action.choices


def test_every_command_in_the_document_names_a_real_subcommand_and_real_options():
    parser, choices = subparsers()
    top_options = {o for a in parser._actions for o in a.option_strings}
    commands = []
    for block in re.findall(r"```\n(.*?)```", TEXT, re.S):
        for line in block.splitlines():
            if line.startswith("python -m outbound "):
                commands.append(line)
    assert len(commands) >= 12
    for line in commands:
        tokens = shlex.split(line)[3:]
        while tokens and tokens[0].startswith("--"):
            assert tokens[0] in top_options, line
            tokens = tokens[2:]
        sub, rest = tokens[0], tokens[1:]
        assert sub in choices, line
        known = {o for a in choices[sub]._actions for o in a.option_strings}
        for tok in rest:
            if tok.startswith("--"):
                assert tok in known, (line, tok)
    assert {shlex.split(l)[3:][0] if not shlex.split(l)[3].startswith("--") else shlex.split(l)[5] for l in commands} == set(choices)


def test_every_documented_file_the_commands_read_exists():
    for name in ("examples/config.example.json", "examples/zone_healthy.json", "examples/zone_broken.json", "contracts/hunter/person_find.doc.json", "contracts/instantly/campaigns_analytics.doc.json", "contracts/instantly/emails_list.doc.json", "tools/make_sample_list.py"):
        assert name in TEXT and (OUTBOUND / name).exists(), name


def test_every_page_a_source_file_cites_is_in_the_document_with_the_same_read_date():
    for vendor in VENDORS:
        source = (OUTBOUND / "contracts" / vendor / "SOURCE.md").read_text(encoding="utf-8")
        assert READ_ON.get(vendor, "2026-12-13") in source
        urls = {u.rstrip(".,)/") for u in re.findall(r"https://[^\s|,)`]+", source) if "//api." not in u and "leadconnectorhq" not in u}  # API hosts are not pages
        assert urls, vendor
        for url in urls:
            assert url in TEXT, (vendor, url)
    assert "2026-12-13" in TEXT


def test_every_contract_fixture_is_tagged_doc_or_assumed_in_its_source_file_and_none_is_observed():
    for vendor in VENDORS:
        folder = OUTBOUND / "contracts" / vendor
        source = (folder / "SOURCE.md").read_text(encoding="utf-8")
        for fixture in folder.glob("*.json"):
            assert fixture.name in source, f"{fixture.name} has no row in {vendor}/SOURCE.md"
            assert ".doc." in fixture.name or ".assumed." in fixture.name
        assert "observed" not in source.lower().replace("no fixture is `observed`", "")


def sentences(text: str) -> list[str]:
    return [s for s in re.split(r"(?<=[.!?])\s+|\n\n|\n", text) if s.strip()]


def test_no_sentence_calls_a_vendor_integration_verified_live_or_in_production_unless_it_says_it_is_not():
    for name, text in (("docs", TEXT), ("outbound README", README)):
        for s in sentences(text):
            if re.search(r"\b(verified|live|production)\b", s, re.I) and re.search("|".join(VENDORS), s, re.I):
                assert re.search(r"\b(not|never|no|nothing|cannot)\b", s, re.I), f"{name}: {s.strip()[:120]}"


def test_the_document_states_what_the_proof_is_and_is_not_in_plain_words():
    needle = "built and tested against stand-in servers written from the vendor documentation"
    assert needle in TEXT
    assert README == "" or needle in README
    for banned in ("—", "–"):
        assert banned not in TEXT and banned not in README
    assert " - " not in TEXT.replace("|---|", "")
