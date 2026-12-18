# Lead desk

A small lead desk on PostgreSQL: import a CSV of prospects without creating duplicates, find a person by the end of a phone number, turn a prospect into a lead, move it through pipeline stages, assign it to an agent, keep notes and schedule a callback. Python and psycopg 3, with every rule that matters also held by the database.

It sits beside the HighLevel pieces in this repo and does not call HighLevel. It was built against a local Postgres 17 only; there are no real leads or users in it.

## What it does

- **Import with duplicate prevention.** `import_csv` reads a CSV (header names matched by alias, BOM ignored) and writes one prospect per row. A phone number is reduced to one spelling (`0917 123 4567`, `+63 917 123 4567` and `9171234567` are the same Philippine mobile; a US region is supported) and an email to lower case. A row whose phone or email is already on the desk, or earlier in the same file, is skipped whole, claims nothing, and the rest of the file still loads. Each import leaves a batch record with the counts: total, created, duplicate in file, duplicate on the desk, invalid.
- **Phone number search.** `search` finds leads and prospects by any spelling of a number or by its last four or more digits, and by text in the name, company or email. `%` and `_` are matched literally. A converted prospect is not listed beside its lead.
- **Prospect to lead.** `convert` makes a lead with the prospect's details, moves the phone and email claims to the lead in the same transaction, locks the prospect row so two agents converting at once make one lead, and returns the same lead if it is called twice.
- **Pipeline.** Stages `new`, `contacted`, `qualified`, `proposal`, `won`, `lost`. A lead can only take the next step in the graph; a lost lead can be reopened to `contacted`; `won` is final. `pipeline_counts` returns the number of leads per stage.
- **Assignment, notes, callbacks.** `assign` needs an active agent and records who held the lead before. Notes are append only. A lead has at most one open callback: scheduling again moves it. `due_callbacks` lists callbacks due at or before a given time, oldest first, optionally for one agent; `complete_callback` closes one once. Closing a lead as won or lost closes its callback.
- **Rules in the database.** One row per phone number or email in the whole desk (a primary key), an identity belongs to a prospect or a lead and never both, notes and events refuse update and delete through a trigger, the stage list and a non blank note are check constraints, and the one open callback per lead is a partial unique index. A test inserts past the Python code to prove each.

## Run it

```bash
cd leaddesk
pip install -r requirements.txt
docker run -d --name leaddesk-pg -e POSTGRES_PASSWORD=pw -e POSTGRES_DB=leaddesk -p 55432:5432 postgres:17
export DATABASE_URL_TEST=postgresql://postgres:pw@127.0.0.1:55432/leaddesk
python -m pytest -q          # 97 tests
python mutants.py            # breaks one guard at a time in a copy, the suite must go red
```

With `DATABASE_URL_TEST` unset the tests skip and say why; `LEADDESK_REQUIRE_PG=1` (set in CI) turns the skip into a failure.

A real run (2026-12-18) of one file with four rows: a repeated person written as `0917 123 4567` and `+63 917 123 4567`, and a row with neither a phone nor an email. The same file loaded a second time:

```python
from leaddesk import connect, import_csv   # connect(url) uses the leaddesk schema from schema.sql

print(import_csv(conn, text, "december-farm-list"))
# {'batch_id': 1, 'total': 4, 'created': 2, 'duplicate_in_file': 1, 'duplicate_existing': 0, 'invalid': 1}
print(import_csv(conn, text, "december-farm-list"))
# {'batch_id': 2, 'total': 4, 'created': 0, 'duplicate_in_file': 1, 'duplicate_existing': 2, 'invalid': 1}
```

## What was measured

| Check | Result on 2026-12-18 |
|---|---|
| Test suite on PostgreSQL 17.12, Python 3.13, psycopg 3.3.6 | 97 passed in 10.28 s ([record](../docs/test-runs/2026-12-18-leaddesk-pytest.txt)) |
| Random imports against a first claim wins model | 40 seeded runs of 60 rows each, every one matched |
| Eight sessions converting one prospect at once | one lead, one of the eight calls reports it created it, no error |
| Breakages | 32 of 32 caught, across the phone and email normaliser, the import, search, conversion, the stage graph, notes, callbacks and the schema ([record](../docs/test-runs/2026-12-18-leaddesk-mutants.txt)) |

## Limits

- Not connected to HighLevel, a dialer or any phone system. A Five9 style dialer is not built.
- No web screen; it is a library and a schema, driven by the tests.
- Phone normalising covers Philippine and US numbers only; another region is refused, not guessed.
- Callbacks are listed when due, not sent: nothing pages an agent.
