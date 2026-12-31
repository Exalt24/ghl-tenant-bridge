# Access to PostgreSQL and HighLevel

Moving a small business's old Access file into a real database and a CRM, with every source row accounted for. `sample_legacy.mdb` is a made-up file with the faults old files have: the same customer typed twice, a blank name, a broken email, jobs that point at a customer who is gone.

## What it does

1. `export_mdb.ps1` reads the Access file, read only, and writes each table and each saved query to CSV.
2. `migrate.py` cleans and checks the rows, then writes `migration_report.xlsx` (a summary sheet and an exceptions sheet with a reason per row), `crm_contacts.csv` and, with `--database-url`, loads PostgreSQL.
3. `push_ghl.py` upserts the cleaned contacts into one HighLevel sub-account and reads each one back.

The rules:

- A source row ends in exactly one place: loaded, merged into the earlier copy of the same person, or rejected with its reason. The run stops if the numbers do not add up.
- Two rows are one person when the phone or the email match after formatting. A row that matches two different customers is rejected, not guessed. A second phone or email that is not carried over is written in the exceptions sheet.
- The database enforces what the old file did not: unique phone and email, a foreign key from job to customer, no negative amounts.

## Run it

```
python -m pip install -r requirements-dev.txt
python migrate.py export out
python migrate.py export out --database-url postgresql://postgres:pw@127.0.0.1:5432/postgres
python push_ghl.py out/crm_contacts.csv            # lists what would be sent
GHL_PIT=... GHL_LOCATION_ID=... python push_ghl.py out/crm_contacts.csv --write
```

To rebuild and re-export the sample file (Windows, 32-bit PowerShell, because the Jet engine that ships with Windows is 32-bit):

```
C:\Windows\SysWOW64\WindowsPowerShell\v1.0\powershell.exe -ExecutionPolicy Bypass -File build_sample_mdb.ps1
C:\Windows\SysWOW64\WindowsPowerShell\v1.0\powershell.exe -ExecutionPolicy Bypass -File export_mdb.ps1
```

## Checked, 2026-12-31

- The sample file: 10 customers became 6 loaded, 2 merged and 2 rejected; 12 jobs became 7 loaded and 5 rejected.
- The jobs the migration rejects as having no customer include the ones Access's own saved query lists, and each email Access lists as repeated ends up on one customer.
- The load was run twice against PostgreSQL 17 with no duplicate rows.
- The push was run twice against a HighLevel developer sandbox: the first run created 6 contacts, the second created none.
- `python -m pytest -q` (random messy files included) and `python mutants.py`, which breaks one rule at a time and needs the tests to fail.
