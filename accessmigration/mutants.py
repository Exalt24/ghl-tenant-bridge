"""Break one rule at a time in a copy of the package; the tests must go red for each."""
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).parent
MUTANTS = [
    ("migrate.py", "    if len(digits) == 11 and digits.startswith(country):", "    if False:", "country code not stripped"),
    ("migrate.py", "value = (raw or \"\").strip().lower()", "value = (raw or \"\").strip()", "email case splits a person"),
    ("migrate.py", "key=lambda r: (r.get(\"CreatedOn\") or \"9999\", int(r[\"CustomerID\"]))", "key=lambda r: 0", "later copy wins"),
    ("migrate.py", "if len(matches) > 1:", "if False:", "two customers silently joined"),
    ("migrate.py", "                    index[value] = kept", "                    pass", "a filled detail is not indexed"),
    ("migrate.py", "if value and kept[key] != value:", "if False:", "a dropped number is not written down"),
    ("migrate.py", "if not name:", "if False:", "nameless customer loaded"),
    ("migrate.py", "if not phone and not email:", "if False:", "unreachable customer loaded"),
    ("migrate.py", "id_map[legacy_id] = kept[\"legacy_id\"]", "pass", "merged customer's jobs lost"),
    ("migrate.py", "if not amount.is_finite() or amount < 0:", "if not amount.is_finite():", "negative amount loaded"),
    ("migrate.py", "if len(ids) != result[\"source\"][table] or len(set(ids)) != len(ids):", "if False:", "lost rows pass"),
    ("migrate.py", "\"ON CONFLICT (legacy_id) DO UPDATE SET customer_id", "\"ON CONFLICT (legacy_id) DO NOTHING --", "second run not idempotent"),
    ("push_ghl.py", "if error.code in (429, 502, 503, 504) and attempt < retries:", "if False:", "no retry on a rate limit"),
    ("push_ghl.py", "if want and (got or \"\").lower() != want.lower()]", "if False]", "read back not compared"),
    ("push_ghl.py", "if not args.write:", "if False:", "sends without --write"),
]


def main():
    caught = 0
    skipped = 0
    for name, old, new, label in MUTANTS:
        with tempfile.TemporaryDirectory() as folder:
            for path in HERE.glob("*.py"):
                shutil.copy(path, folder)
            shutil.copytree(HERE / "export", Path(folder) / "export")
            target = Path(folder) / name
            text = target.read_text(encoding="utf-8")
            if text.count(old) != 1:
                print(f"STALE   {label}: the line it breaks is not there exactly once")
                return 1
            # The PostgreSQL rule can only be judged where a database is there to judge it.
            if label == "second run not idempotent" and not os.environ.get("DATABASE_URL_TEST"):
                skipped += 1
                print(f"skipped {label}: no DATABASE_URL_TEST")
                continue
            target.write_text(text.replace(old, new), encoding="utf-8")
            run = subprocess.run([sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", "test_migration.py"],
                                 cwd=folder, capture_output=True, timeout=120)
            survived = run.returncode == 0
            caught += not survived
            print(("SURVIVED" if survived else "caught  ") + f" {label}")
    print(f"{caught}/{len(MUTANTS) - skipped} mutants caught")
    return 0 if caught == len(MUTANTS) - skipped else 1


if __name__ == "__main__":
    sys.exit(main())
