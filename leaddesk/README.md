# Lead desk

A small lead desk on PostgreSQL, the lead management core of a CRM: import a CSV of prospects without creating duplicates, find a person by the end of a phone number, turn a prospect into a lead, move it through pipeline stages, assign it to an agent, keep notes, schedule a callback and link each call recording to the lead it belongs to. Python and psycopg 3, with every rule that matters also held by the database.

It has its own screen and a small API, and it can pull in the contacts of a HighLevel sub-account. It was built and tested on Postgres 17 with sample rows, and runs on Neon's Postgres with contacts read from a HighLevel sandbox sub-account.

## What it does

- **Import with duplicate prevention.** `import_csv` reads a CSV (header names matched by alias, BOM ignored) and writes one prospect per row. A phone number is reduced to one spelling (`0917 123 4567`, `+63 917 123 4567` and `9171234567` are the same Philippine mobile; a US region is supported) and an email to lower case. A row whose phone or email is already on the desk, or earlier in the same file, is skipped whole, claims nothing, and the rest of the file still loads. Each import leaves a batch record with the counts: total, created, duplicate in file, duplicate on the desk, invalid.
- **Phone number search.** `search` finds leads and prospects by any spelling of a number or by its last four or more digits, and by text in the name, company or email. `%` and `_` are matched literally. A converted prospect is not listed beside its lead.
- **Prospect to lead.** `convert` makes a lead with the prospect's details, moves the phone and email claims to the lead in the same transaction, locks the prospect row so two agents converting at once make one lead, and returns the same lead if it is called twice.
- **Pipeline.** Stages `new`, `contacted`, `qualified`, `proposal`, `won`, `lost`. A lead can only take the next step in the graph; a lost lead can be reopened to `contacted`; `won` is final. `pipeline_counts` returns the number of leads per stage.
- **Assignment, notes, callbacks.** `assign` needs an active agent and records who held the lead before. Notes are append only. A lead has at most one open callback: scheduling again moves it. `due_callbacks` lists callbacks due at or before a given time, oldest first, optionally for one agent; `complete_callback` closes one once. Closing a lead as won or lost closes its callback.
- **Call recordings.** `attach_recording` stores a recording by reference with the caller's number, the call time and its length, and links it to the lead that owns that number in any spelling. The same reference and call twice returns the first row; the same reference for another call is refused. A recording whose caller is not a lead yet (unknown, or still a prospect) stays unlinked, and `rematch_recordings` links it once the caller has been converted. `recordings_for` lists a lead's recordings, earliest first, and a trigger stops a linked recording's call or lead from being changed. Only the reference is stored, never the audio.
- **Rules in the database.** One row per phone number or email in the whole desk (a primary key), an identity belongs to a prospect or a lead and never both, notes and events refuse update and delete through a trigger, the stage list and a non blank note are check constraints, and the one open callback per lead is a partial unique index. A test inserts past the Python code to prove each.

## The screen, the API and the commands

```bash
export DATABASE_URL=postgresql://...      # the schema is made on first start
export LEADDESK_PASSWORD=...              # required: the desk is not served without one
python -m leaddesk serve --port 8000      # open http://127.0.0.1:8000, any user name, that password
python -m leaddesk init | import file.csv | import-highlevel | due
```

The screen shows the count in each stage, the callbacks due, the newest people and a search box, takes a CSV upload, adds agents, turns a prospect into a lead, and on a lead's page moves the stage, assigns it, keeps notes, sets a callback and lists its recordings. A dialer hands a call over with `POST /api/recordings` (`caller_phone`, `recording_ref`, `started_at`, `duration_s`) and `GET /api/due` lists the callbacks due. Every page and call needs HTTP Basic with the password, a form posted from another site is refused by its Origin header, and `/healthz` is the only open address.

A copy runs on Render's free plan against Neon Postgres, behind its password. On 2026-12-31 it was driven there end to end: a contact read from a HighLevel sandbox sub-account and a sample CSV came in, the repeat of each created nothing, a recording posted before its caller was a lead was linked on conversion, and the stage, owner, note and callback were set from the screen's forms.

`HIGHLEVEL_TOKEN` (a private integration token with `contacts.readonly`) and `HIGHLEVEL_LOCATION_ID` turn on the HighLevel import, on the screen and as `import-highlevel`. It reads only, follows the API's cursor, and goes through the same duplicate rules as a file, so running it again creates nothing new.

## Run the tests

```bash
cd leaddesk
pip install -r requirements.txt
docker run -d --name leaddesk-pg -e POSTGRES_PASSWORD=pw -e POSTGRES_DB=leaddesk -p 55432:5432 postgres:17
export DATABASE_URL_TEST=postgresql://postgres:pw@127.0.0.1:55432/leaddesk
python -m pytest -q          # 119 tests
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

| Check | Result |
|---|---|
| Test suite on PostgreSQL 17.12, Python 3.13, psycopg 3.3.11 (2026-12-31) | 119 passed in 21.16 s ([record](../docs/test-runs/2026-12-31-leaddesk-pytest.txt)) |
| Random imports against a first claim wins model | 40 seeded runs of 60 rows each, every one matched |
| Eight sessions converting one prospect at once | one lead, one of the eight calls reports it created it, no error |
| Six recordings arriving while their caller is being converted | no error; after ematch_recordings all six are linked to the one lead |
| Breakages (2026-12-31) | 50 of 50 caught, across the phone and email normaliser, the import, search, conversion, the stage graph, notes, callbacks, call recordings, the schema, the screen and the HighLevel import ([record](../docs/test-runs/2026-12-31-leaddesk-mutants.txt)) |

## Limits

- No dialer platform integration is built; recordings arrive as references handed to `attach_recording` or `POST /api/recordings`.
- HighLevel is read only here: nothing done on the desk is written back to it.
- One shared password, not a sign-in per agent: a note's author is chosen from the list.
- Phone normalising covers Philippine and US numbers only; another region is refused, not guessed.
- Callbacks are listed when due, not sent: nothing pages an agent.
