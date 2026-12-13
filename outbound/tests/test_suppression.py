from __future__ import annotations

import os

from outbound.suppression import Suppression


def test_an_address_is_matched_under_every_spelling_and_a_domain_matches_its_own_names_only():
    sup = Suppression(["Jane+one@Acme.com", "@gone.io"])
    assert sup.matches("jane@acme.com") == "address"
    assert sup.matches("jane+x@acme.com") == "address"
    assert sup.matches("janet@acme.com") is None
    assert sup.matches("al@gone.io") == "domain"
    assert sup.matches("al@sub.gone.io") is None


def test_adding_twice_reports_new_once_and_a_non_address_is_refused():
    sup = Suppression()
    assert sup.add("a@x.com") is True
    assert sup.add("A+t@X.com") is False
    assert sup.add("not an address") is False
    assert sup.add("@") is False
    assert sup.add("@bad domain") is False
    assert len(sup) == 1 and sup.entries() == ["a@x.com"]


def test_plus_addressing_off_keeps_tags_distinct():
    sup = Suppression(["a+t@x.com"], strip_plus=False)
    assert sup.matches("a+t@x.com") == "address" and sup.matches("a@x.com") is None


def test_save_and_load_round_trip_with_comments_blank_lines_and_a_missing_file(tmp_path):
    path = tmp_path / "sub" / "suppression.txt"
    assert len(Suppression.load(path)) == 0
    Suppression(["b@x.com", "a@x.com", "@gone.io"]).save(path)
    assert path.read_text(encoding="utf-8") == "a@x.com\nb@x.com\n@gone.io\n"
    path.write_text("# unsubscribed\n\nA@X.com\n  @Gone.IO \nnot-an-address\n", encoding="utf-8")
    loaded = Suppression.load(path)
    assert loaded.entries() == ["a@x.com", "@gone.io"]


def test_a_failed_save_leaves_the_old_file_whole_and_no_temp_file(tmp_path, monkeypatch):
    path = tmp_path / "s.txt"
    Suppression(["a@x.com"]).save(path)
    real_replace = os.replace

    def boom(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", boom)
    try:
        Suppression(["a@x.com", "b@x.com"]).save(path)
    except OSError:
        pass
    monkeypatch.setattr(os, "replace", real_replace)
    assert path.read_text(encoding="utf-8") == "a@x.com\n"
    assert [p.name for p in tmp_path.iterdir()] == ["s.txt"]
