"""The sample generator knows exactly which defects it injected, so the cleaner is checked against ground truth rather than against itself."""

from __future__ import annotations

import pytest

from outbound import hygiene
from outbound.suppression import Suppression
from tools.make_sample_list import build_sample, write_sample


def clean(rows, suppression):
    return hygiene.clean_rows(rows, ["email", "first_name", "last_name", "company", "title"], suppression=Suppression(suppression))


@pytest.mark.parametrize("seed", [1, 2, 3, 2026])
def test_the_cleaner_reports_exactly_the_defects_that_were_injected(seed):
    rows, suppression, expected = build_sample(seed, 2000)
    assert len(rows) == 2000
    result = clean(rows, suppression)
    assert result.counts == expected
    assert len(result.kept) == 2000 - sum(expected.values())


def test_the_sample_is_deterministic_and_scales():
    assert build_sample(5, 500)[0] == build_sample(5, 500)[0]
    rows, sup, expected = build_sample(5, 500)
    assert len(rows) == 500 and clean(rows, sup).counts == expected


def test_the_files_written_are_what_the_cleaner_command_reads(tmp_path):
    from outbound.cli import main

    expected = write_sample(tmp_path, 2026, 2000)
    assert main(["clean", str(tmp_path / "leads_2000.csv"), str(tmp_path / "clean.csv"), "--suppression", str(tmp_path / "suppression.txt"), "--dropped", str(tmp_path / "dropped.csv")]) == 0
    rows, _ = hygiene.read_csv(tmp_path / "clean.csv")
    assert len(rows) == 2000 - sum(expected.values())
    dropped, _ = hygiene.read_csv(tmp_path / "dropped.csv")
    assert len(dropped) == sum(expected.values())
