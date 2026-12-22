import random
import threading
import time
from datetime import datetime, timedelta, timezone

import psycopg
import pytest

from leaddesk import (DeskError, add_note, assign, attach_recording, complete_callback, connect, convert, due_callbacks,
                      import_csv, normalise_email, normalise_phone, pipeline_counts, recordings_for,
                      rematch_recordings, schedule_callback, search, set_stage)

UTC = timezone.utc
T0 = datetime(2026, 12, 18, 9, 0, tzinfo=UTC)


def one(conn, sql, *args):
    return conn.execute(sql, args).fetchone()[0]


# ------------------------------------------------------------------ normalising

@pytest.mark.parametrize("raw", ["0917 123 4567", "09171234567", "+63 917 123 4567", "+63-917-123-4567",
                                 "(0917) 123-4567", "9171234567", "639171234567", "0063 917 123 4567"])
def test_every_spelling_of_one_philippine_mobile_is_the_same(raw):
    assert normalise_phone(raw) == "+639171234567"


def test_us_numbers_and_the_region_switch():
    assert normalise_phone("(415) 555-2671", "US") == "+14155552671"
    assert normalise_phone("1-415-555-2671", "US") == "+14155552671"
    assert normalise_phone("415 555 2671") is None  # not a Philippine number
    assert normalise_phone("+1 415 555 2671") == "+14155552671"


@pytest.mark.parametrize("raw", [None, "", "abc", "12345", "0917 123", "+0 123 456 789", "09171234567890123456",
                                 "0817 123 4567"])
def test_unusable_numbers_are_refused(raw):
    assert normalise_phone(raw) is None


def test_email_is_lower_cased_and_checked():
    assert normalise_email("  Ana.Cruz@Example.COM ") == "ana.cruz@example.com"
    for bad in (None, "", "no-at-sign", "a@b", "a b@c.com", "a@b.c", "a@@b.com"):
        assert normalise_email(bad) is None


# ------------------------------------------------------------------ import and duplicate prevention

CSV = """Name,Company,Mobile,Email
Ana Cruz,Acme,0917 123 4567,ana@acme.test
Ben Reyes,Beta,+63 918 555 0001,BEN@beta.test
Cara Lim,Core,,cara@core.test
"""


def test_import_creates_prospects_and_a_batch_record(conn):
    r = import_csv(conn, CSV, "december list")
    assert (r["total"], r["created"], r["duplicate_in_file"], r["duplicate_existing"], r["invalid"]) == (3, 3, 0, 0, 0)
    assert one(conn, "select count(*) from prospects") == 3
    assert one(conn, "select count(*) from identities") == 5
    assert one(conn, "select created from import_batches where id=%s", r["batch_id"]) == 3


def test_the_same_file_twice_creates_nothing_the_second_time(conn):
    import_csv(conn, CSV, "first")
    r = import_csv(conn, CSV, "again")
    assert (r["created"], r["duplicate_existing"]) == (0, 3)
    assert one(conn, "select count(*) from prospects") == 3


def test_a_phone_in_another_spelling_is_a_duplicate(conn):
    import_csv(conn, CSV, "first")
    r = import_csv(conn, "Name,Phone\nAna again,+639171234567\nAna third,(0917) 123 4567\n", "second")
    assert (r["created"], r["duplicate_existing"], r["duplicate_in_file"]) == (0, 1, 1)


def test_an_email_in_another_case_is_a_duplicate(conn):
    import_csv(conn, CSV, "first")
    r = import_csv(conn, "Name,Email\nAna,ANA@ACME.TEST\n", "second")
    assert (r["created"], r["duplicate_existing"]) == (0, 1)


def test_duplicates_inside_one_file_are_counted_apart_from_existing_ones(conn):
    r = import_csv(conn, "Name,Phone,Email\nA,0917 000 0001,a@x.test\nB,09170000001,\nC,,A@X.TEST\nD,0917 000 0002,d@x.test\n", "f")
    assert (r["created"], r["duplicate_in_file"], r["duplicate_existing"]) == (2, 2, 0)


def test_a_row_matching_on_only_one_key_is_skipped_and_claims_nothing(conn):
    import_csv(conn, "Name,Phone,Email\nA,0917 000 0001,a@x.test\n", "f")
    r = import_csv(conn, "Name,Phone,Email\nB,0917 000 0002,a@x.test\n", "g")
    assert (r["created"], r["duplicate_existing"]) == (0, 1)
    # the phone of the skipped row was not left claimed: a later row may use it
    assert import_csv(conn, "Name,Phone\nC,0917 000 0002\n", "h")["created"] == 1


def test_a_bad_row_does_not_stop_the_batch(conn):
    r = import_csv(conn, "Name,Phone,Email\nA,0917 000 0001,\nbad,12,notmail\nC,0917 000 0003,\n\n,,\n", "f")
    assert (r["total"], r["created"], r["invalid"]) == (3, 2, 1)


def test_headers_are_matched_by_alias_and_a_bom_is_ignored(conn):
    r = import_csv(conn, "\ufeffFull Name,Organization,Mobile Number,E-mail\nAna,Acme,0917 000 0001,a@x.test\n", "f")
    assert r["created"] == 1
    assert conn.execute("select name, company from prospects").fetchone() == ("Ana", "Acme")


def test_a_file_without_a_phone_or_email_column_is_refused(conn):
    with pytest.raises(DeskError):
        import_csv(conn, "Name,Company\nAna,Acme\n", "f")


def test_region_decides_how_a_national_number_reads(conn):
    r = import_csv(conn, "Name,Phone\nA,415 555 2671\n", "f", region="US")
    assert r["created"] == 1 and one(conn, "select phone_norm from prospects") == "+14155552671"


def test_the_database_refuses_a_second_claim_on_a_number_even_without_the_python_check(conn):
    import_csv(conn, "Name,Phone\nA,0917 000 0001\n", "f")
    pid = one(conn, "select id from prospects")
    with pytest.raises(psycopg.errors.UniqueViolation):
        conn.execute("insert into identities(kind, value, prospect_id) values ('phone','+639170000001',%s)", (pid,))


def test_an_identity_belongs_to_exactly_one_owner(conn):
    import_csv(conn, "Name,Phone\nA,0917 000 0001\n", "f")
    pid = one(conn, "select id from prospects")
    lid, _ = convert(conn, pid)
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute("update identities set prospect_id=%s where lead_id=%s", (pid, lid))


# ------------------------------------------------------------------ search

@pytest.fixture
def loaded(conn):
    import_csv(conn, CSV + "Dan 100%,Dee_Co,0917 777 8888,dan@wild.test\n", "f")
    return conn


def test_phone_search_takes_any_spelling_and_the_last_digits(loaded):
    for q in ("0917 123 4567", "+63 917 123 4567", "4567", "123-4567", "(0917) 123 4567"):
        found = search(loaded, q)
        assert [r["name"] for r in found] == ["Ana Cruz"], q


def test_search_needs_four_digits_to_match_on_a_number(loaded):
    assert search(loaded, "567") == []


def test_text_search_covers_name_company_and_email_case_insensitively(loaded):
    assert [r["name"] for r in search(loaded, "ben rey")] == ["Ben Reyes"]
    assert [r["name"] for r in search(loaded, "CORE")] == ["Cara Lim"]
    assert [r["name"] for r in search(loaded, "ana@acme")] == ["Ana Cruz"]


def test_wildcards_are_matched_literally(loaded):
    assert [r["name"] for r in search(loaded, "100%")] == ["Dan 100%"]
    assert [r["name"] for r in search(loaded, "Dee_C")] == ["Dan 100%"]
    assert [r["name"] for r in search(loaded, "%")] == ["Dan 100%"]
    assert search(loaded, "D_e") == []


def test_search_labels_leads_and_prospects_and_an_empty_query_finds_nothing(loaded):
    pid = one(loaded, "select id from prospects where name='Ana Cruz'")
    convert(loaded, pid)
    found = search(loaded, "a")
    kinds = {r["name"]: r["kind"] for r in found}
    assert kinds["Ana Cruz"] == "lead" and kinds["Ben Reyes"] == "prospect"
    assert [r["name"] for r in found].count("Ana Cruz") == 1
    assert search(loaded, "  ") == []


# ------------------------------------------------------------------ conversion

def test_converting_makes_a_lead_with_the_prospects_details_and_moves_the_claim(conn, agents):
    import_csv(conn, CSV, "december list")
    pid = one(conn, "select id from prospects where name='Ana Cruz'")
    lid, created = convert(conn, pid, agents["Ana"])
    assert created
    row = conn.execute("select name, phone_norm, email_norm, stage, owner_id, source from leads where id=%s", (lid,)).fetchone()
    assert row == ("Ana Cruz", "+639171234567", "ana@acme.test", "new", agents["Ana"], "december list")
    assert one(conn, "select status from prospects where id=%s", pid) == "converted"
    assert one(conn, "select count(*) from identities where lead_id=%s and prospect_id is null", lid) == 2
    r = import_csv(conn, "Name,Phone\nAna again,09171234567\n", "later")
    assert r["duplicate_existing"] == 1  # the lead still blocks the number


def test_converting_twice_returns_the_same_lead(conn):
    import_csv(conn, CSV, "f")
    pid = one(conn, "select id from prospects limit 1")
    first = convert(conn, pid)
    assert convert(conn, pid) == (first[0], False)
    assert one(conn, "select count(*) from leads") == 1


def test_convert_refuses_unknown_prospects_and_unknown_or_inactive_owners(conn, agents):
    import_csv(conn, CSV, "f")
    pid = one(conn, "select id from prospects limit 1")
    for bad in ({"prospect_id": 999}, {"prospect_id": pid, "owner_id": 999}, {"prospect_id": pid, "owner_id": agents["Retired"]}):
        with pytest.raises(DeskError):
            convert(conn, **bad)
    assert one(conn, "select count(*) from leads") == 0
    assert one(conn, "select status from prospects where id=%s", pid) == "new"


def test_parallel_conversions_of_one_prospect_make_one_lead(url):
    c = connect(url)
    import_csv(c, CSV, "f")
    pid = one(c, "select id from prospects limit 1")
    results, errors_seen = [], []

    def go():
        mine = connect(url)
        try:
            results.append(convert(mine, pid))
        except Exception as exc:  # noqa: BLE001
            errors_seen.append(exc)
        finally:
            mine.close()

    threads = [threading.Thread(target=go) for _ in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert not errors_seen
    assert len({lid for lid, _ in results}) == 1 and [made for _, made in results].count(True) == 1
    assert one(c, "select count(*) from leads") == 1
    c.close()


def test_a_second_conversion_waits_for_the_first_and_returns_its_lead(url):
    # The threads above overlap only by luck. Here the first conversion is still uncommitted when the second one starts.
    first, second = connect(url), connect(url)
    import_csv(first, CSV, "f")
    pid = one(first, "select id from prospects limit 1")
    results, errors_seen = [], []

    def go():
        try:
            results.append(convert(second, pid))
        except Exception as exc:  # noqa: BLE001
            errors_seen.append(exc)

    thread = threading.Thread(target=go)
    watcher = connect(url)
    with first.transaction():
        lid, made = convert(first, pid)
        thread.start()
        deadline = time.monotonic() + 10
        while thread.is_alive() and time.monotonic() < deadline:
            if one(watcher, "select count(*) from pg_locks where pid=%s and not granted", second.info.backend_pid):
                break
            time.sleep(0.02)
    thread.join(10)
    assert made and not errors_seen and results == [(lid, False)]
    for c in (first, second, watcher):
        c.close()


# ------------------------------------------------------------------ pipeline, assignment, notes

@pytest.fixture
def lead(conn, agents):
    import_csv(conn, CSV, "f")
    lid, _ = convert(conn, one(conn, "select id from prospects where name='Ana Cruz'"), agents["Ana"])
    return lid


def test_the_stage_path_forward_and_the_events_it_leaves(conn, lead):
    for stage in ("contacted", "qualified", "proposal", "won"):
        set_stage(conn, lead, stage)
    assert one(conn, "select stage from leads where id=%s", lead) == "won"
    kinds = [r[0] for r in conn.execute("select kind from lead_events where lead_id=%s order by id", (lead,))]
    assert kinds == ["converted", "stage", "stage", "stage", "stage"]


@pytest.mark.parametrize("path,bad", [([], "qualified"), (["contacted"], "proposal"), (["contacted"], "won"),
                                       (["contacted", "qualified", "proposal", "won"], "lost"),
                                       (["contacted"], "new"), ([], "nonsense")])
def test_a_stage_that_skips_ahead_or_leaves_won_is_refused(conn, lead, path, bad):
    for stage in path:
        set_stage(conn, lead, stage)
    before = one(conn, "select stage from leads where id=%s", lead)
    with pytest.raises(DeskError):
        set_stage(conn, lead, bad)
    assert one(conn, "select stage from leads where id=%s", lead) == before


def test_a_lost_lead_can_be_reopened(conn, lead):
    set_stage(conn, lead, "contacted")
    set_stage(conn, lead, "lost")
    set_stage(conn, lead, "contacted")
    assert one(conn, "select stage from leads where id=%s", lead) == "contacted"


def test_assignment_needs_an_active_agent_and_records_who_held_it_before(conn, lead, agents):
    assign(conn, lead, agents["Ben"])
    assert one(conn, "select owner_id from leads where id=%s", lead) == agents["Ben"]
    detail = conn.execute("select detail from lead_events where lead_id=%s and kind='assigned'", (lead,)).fetchone()[0]
    assert detail == {"from_owner": agents["Ana"], "to_owner": agents["Ben"]}
    for bad in (agents["Retired"], 999):
        with pytest.raises(DeskError):
            assign(conn, lead, bad)
    with pytest.raises(DeskError):
        assign(conn, 999, agents["Ana"])
    assert one(conn, "select owner_id from leads where id=%s", lead) == agents["Ben"]


def test_notes_are_kept_in_order_and_can_not_be_changed_or_removed(conn, lead, agents):
    n1 = add_note(conn, lead, agents["Ana"], "  asked for a quote  ")
    add_note(conn, lead, agents["Ben"], "sent it")
    assert [r[0] for r in conn.execute("select body from lead_notes where lead_id=%s order by id", (lead,))] == ["asked for a quote", "sent it"]
    with pytest.raises(psycopg.errors.RestrictViolation):
        conn.execute("update lead_notes set body='x' where id=%s", (n1,))
    with pytest.raises(psycopg.errors.RestrictViolation):
        conn.execute("delete from lead_notes where id=%s", (n1,))
    with pytest.raises(psycopg.errors.RestrictViolation):
        conn.execute("update lead_events set kind='x' where lead_id=%s", (lead,))


def test_events_can_not_be_removed_and_the_database_refuses_a_bad_stage_or_blank_note(conn, lead, agents):
    with pytest.raises(psycopg.errors.RestrictViolation):
        conn.execute("delete from lead_events where lead_id=%s", (lead,))
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute("update leads set stage='bogus' where id=%s", (lead,))
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute("insert into lead_notes(lead_id, author_id, body) values (%s,%s,'  ')", (lead, agents["Ana"]))
    assert one(conn, "select count(*) from lead_events where lead_id=%s", lead) == 1


def test_a_note_needs_text_a_real_author_and_a_real_lead(conn, lead, agents):
    for args in ((lead, agents["Ana"], "   "), (lead, 999, "hi"), (lead, agents["Retired"], "hi"), (999, agents["Ana"], "hi")):
        with pytest.raises(DeskError):
            add_note(conn, *args)
    assert one(conn, "select count(*) from lead_notes") == 0


def test_pipeline_counts_cover_every_stage(conn, lead):
    set_stage(conn, lead, "contacted")
    counts = pipeline_counts(conn)
    assert counts == {"new": 0, "contacted": 1, "qualified": 0, "proposal": 0, "won": 0, "lost": 0}


# ------------------------------------------------------------------ callbacks

def test_callbacks_come_due_oldest_first_and_only_once_due(conn, agents):
    import_csv(conn, CSV, "f")
    ids = [convert(conn, p, agents["Ana"])[0] for (p,) in conn.execute("select id from prospects order by id").fetchall()]
    schedule_callback(conn, ids[0], T0 + timedelta(hours=2), reason="second")
    schedule_callback(conn, ids[1], T0 + timedelta(hours=1), reason="first")
    schedule_callback(conn, ids[2], T0 + timedelta(days=1), reason="tomorrow")
    due = due_callbacks(conn, T0 + timedelta(hours=3))
    assert [d["reason"] for d in due] == ["first", "second"]
    assert due_callbacks(conn, T0) == []
    assert due_callbacks(conn, T0 + timedelta(hours=1))[0]["reason"] == "first"  # due at the exact minute counts


def test_scheduling_again_moves_the_one_open_callback(conn, lead):
    a = schedule_callback(conn, lead, T0 + timedelta(hours=1), reason="a")
    b = schedule_callback(conn, lead, T0 + timedelta(days=2), reason="b")
    assert a == b and one(conn, "select count(*) from callbacks where lead_id=%s", lead) == 1
    assert due_callbacks(conn, T0 + timedelta(hours=5)) == []
    with pytest.raises(psycopg.errors.UniqueViolation):
        conn.execute("insert into callbacks(lead_id, due_at) values (%s, now())", (lead,))


def test_completing_a_callback_once_and_scheduling_the_next(conn, lead):
    cb = schedule_callback(conn, lead, T0)
    assert complete_callback(conn, cb, T0 + timedelta(minutes=5)) is True
    assert complete_callback(conn, cb, T0 + timedelta(minutes=6)) is False
    assert due_callbacks(conn, T0 + timedelta(days=1)) == []
    nxt = schedule_callback(conn, lead, T0 + timedelta(days=3))
    assert nxt != cb


def test_a_callback_time_needs_a_zone_and_the_lead_must_be_open(conn, lead):
    with pytest.raises(DeskError):
        schedule_callback(conn, lead, datetime(2026, 12, 18, 9, 0))
    with pytest.raises(DeskError):
        schedule_callback(conn, 999, T0)
    schedule_callback(conn, lead, T0)
    set_stage(conn, lead, "contacted")
    set_stage(conn, lead, "lost")
    assert due_callbacks(conn, T0 + timedelta(days=1)) == []  # closing the lead closes its callback
    with pytest.raises(DeskError):
        schedule_callback(conn, lead, T0 + timedelta(days=2))


def test_due_callbacks_can_be_filtered_by_agent(conn, agents):
    import_csv(conn, CSV, "f")
    a, b = [convert(conn, p, o)[0] for (p,), o in zip(conn.execute("select id from prospects order by id limit 2").fetchall(), (agents["Ana"], agents["Ben"]))]
    schedule_callback(conn, a, T0)
    schedule_callback(conn, b, T0)
    assert [d["lead_id"] for d in due_callbacks(conn, T0, owner_id=agents["Ben"])] == [b]
    assert len(due_callbacks(conn, T0)) == 2


# ------------------------------------------------------------------ call recordings

CALL = datetime(2026, 12, 18, 10, 30, tzinfo=UTC)


@pytest.fixture
def ana(conn):
    import_csv(conn, CSV, "f")
    return convert(conn, one(conn, "select id from prospects where name='Ana Cruz'"))[0]


def test_a_recording_links_to_the_lead_that_owns_the_number_in_any_spelling(conn, ana):
    first = attach_recording(conn, "+63 917 123 4567", "rec-1", CALL, 95)
    second = attach_recording(conn, "0917-123-4567", "rec-2", CALL - timedelta(hours=1), 40)
    assert first["lead_id"] == ana and first["created"] and second["lead_id"] == ana
    assert [r["recording_ref"] for r in recordings_for(conn, ana)] == ["rec-2", "rec-1"]
    kinds = [k for (k,) in conn.execute("select kind from lead_events where lead_id=%s order by id", (ana,)).fetchall()]
    assert kinds == ["converted", "recording", "recording"]


def test_a_recording_from_an_unknown_number_or_a_prospect_stays_unlinked(conn, ana):
    stranger = attach_recording(conn, "0999 000 1111", "rec-3", CALL, 10)
    prospect = attach_recording(conn, "0918 555 0001", "rec-4", CALL, 10)
    assert stranger["lead_id"] is None and prospect["lead_id"] is None
    assert one(conn, "select count(*) from call_recordings where lead_id is null") == 2
    assert recordings_for(conn, ana) == []


def test_a_recording_that_came_first_is_linked_when_its_caller_becomes_a_lead(conn, ana):
    attach_recording(conn, "0918 555 0001", "rec-5", CALL, 61)
    attach_recording(conn, "0999 000 1111", "rec-6", CALL, 12)
    assert rematch_recordings(conn) == 0
    ben = convert(conn, one(conn, "select id from prospects where name='Ben Reyes'"))[0]
    assert rematch_recordings(conn) == 1
    assert [r["recording_ref"] for r in recordings_for(conn, ben)] == ["rec-5"]
    assert one(conn, "select count(*) from call_recordings where lead_id is null") == 1
    assert rematch_recordings(conn) == 0
    kinds = [k for (k,) in conn.execute("select kind from lead_events where lead_id=%s order by id", (ben,)).fetchall()]
    assert kinds == ["converted", "recording"]


def test_the_same_recording_twice_is_stored_once_and_another_call_under_its_reference_is_refused(conn, ana):
    a = attach_recording(conn, "0917 123 4567", "rec-7", CALL, 30)
    b = attach_recording(conn, "09171234567", "rec-7", CALL, 30)
    assert b == {"id": a["id"], "lead_id": ana, "created": False}
    assert one(conn, "select count(*) from call_recordings") == 1
    assert one(conn, "select count(*) from lead_events where kind='recording'") == 1
    with pytest.raises(DeskError):
        attach_recording(conn, "0917 123 4567", "rec-7", CALL + timedelta(minutes=5), 30)
    with pytest.raises(DeskError):
        attach_recording(conn, "0918 555 0001", "rec-7", CALL, 30)


@pytest.mark.parametrize("phone,ref,when,secs", [
    ("0917 123 4567", "  ", CALL, 5),
    ("0917 123 4567", "r", datetime(2026, 12, 18, 10, 30), 5),
    ("0917 123 4567", "r", CALL, -1),
    ("12", "r", CALL, 5),
    (None, "r", CALL, 5),
])
def test_a_recording_needs_a_reference_a_zoned_time_a_duration_and_a_usable_number(conn, ana, phone, ref, when, secs):
    with pytest.raises(DeskError):
        attach_recording(conn, phone, ref, when, secs)
    assert one(conn, "select count(*) from call_recordings") == 0


def test_the_database_holds_the_recording_rules_without_the_python_check(conn, ana):
    attach_recording(conn, "0917 123 4567", "rec-8", CALL, 30)
    ins = "insert into call_recordings(recording_ref, caller_phone, started_at, duration_s) values (%s,'+639171234567',%s,%s)"
    for args in (("rec-8", CALL, 1), ("  ", CALL, 1), ("rec-9", CALL, -5)):
        with pytest.raises(psycopg.Error):
            conn.execute(ins, args)
    assert one(conn, "select count(*) from call_recordings") == 1


def test_a_linked_recording_keeps_its_call_and_its_lead(conn, ana):
    import_csv(conn, "Name,Phone\nEve,0917 000 9999\n", "g")
    eve = convert(conn, one(conn, "select id from prospects where name='Eve'"))[0]
    attach_recording(conn, "0917 123 4567", "rec-10", CALL, 30)
    for sql in ("update call_recordings set lead_id=%s", "update call_recordings set recording_ref='x'",
                "update call_recordings set caller_phone='+639170009999'",
                "update call_recordings set started_at=started_at + interval '1 minute'"):
        with pytest.raises(psycopg.errors.RestrictViolation):
            conn.execute(sql, (eve,) if "%s" in sql else ())
    assert one(conn, "select lead_id from call_recordings where recording_ref='rec-10'") == ana


def test_recordings_and_conversion_racing_end_with_every_recording_linked(url):
    conn = connect(url)
    import_csv(conn, "Name,Phone\nRace,0917 321 0000\n", "race")
    pid = one(conn, "select id from prospects")
    errors_seen = []

    def convert_it():
        c = connect(url)
        try:
            convert(c, pid)
        except Exception as exc:  # noqa: BLE001 - the test reports whatever happened
            errors_seen.append(exc)
        finally:
            c.close()

    def record(i):
        c = connect(url)
        try:
            attach_recording(c, "0917 321 0000", f"race-{i}", CALL + timedelta(minutes=i), 5)
        except Exception as exc:  # noqa: BLE001
            errors_seen.append(exc)
        finally:
            c.close()

    threads = [threading.Thread(target=convert_it)] + [threading.Thread(target=record, args=(i,)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors_seen == []
    rematch_recordings(conn)
    lead = one(conn, "select id from leads")
    assert [r["recording_ref"] for r in recordings_for(conn, lead)] == [f"race-{i}" for i in range(6)]
    conn.close()


# ------------------------------------------------------------------ random worlds against a model

@pytest.mark.parametrize("seed", range(40))
def test_random_imports_match_a_first_claim_wins_model(conn, seed):
    rng = random.Random(seed)
    people = [(f"0917 {rng.randint(0, 40):03d} 0000", f"p{rng.randint(0, 40)}@x.test") for _ in range(60)]
    lines = ["Name,Phone,Email"]
    spell = lambda p: rng.choice([p, p.replace(" ", ""), "+63" + p.replace(" ", "")[1:], p.replace(" ", "-")])
    for i, (ph, em) in enumerate(people):
        lines.append(f"N{i},{spell(ph) if rng.random() < 0.8 else ''},{em.upper() if rng.random() < 0.5 and rng.random() < 0.8 else (em if rng.random() < 0.8 else '')}")
    text = "\n".join(lines) + "\n"
    claimed, expected = set(), 0
    for line in text.splitlines()[1:]:
        _, ph, em = line.split(",")
        keys = {k for k in (("p", normalise_phone(ph)), ("e", normalise_email(em))) if k[1]}
        if not keys or keys & claimed:
            continue
        claimed |= keys
        expected += 1
    r = import_csv(conn, text, "random")
    assert r["created"] == expected
    assert one(conn, "select count(*) from identities") == len(claimed)
    assert r["created"] + r["duplicate_in_file"] + r["duplicate_existing"] + r["invalid"] == r["total"]
