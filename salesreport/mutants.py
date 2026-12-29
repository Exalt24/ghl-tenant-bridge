"""Break one rule at a time in a copy of the package; the tests must go red for each."""
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).parent
MUTANTS = [
    ("metrics.py", "and not str(message.get(\"messageType\", \"\")).startswith(ACTIVITY_PREFIX)", "", "timeline entries count as contact"),
    ("metrics.py", "and message.get(\"status\") != \"failed\")", ")", "failed texts count"),
    ("metrics.py", "return d is not None and day <= d < today", "return d is not None and d == day", "weekend activity lost"),
    ("metrics.py", "if when != first_at:", "if True:", "first call counted as follow-up"),
    ("metrics.py", "and cid not in closed_contacts ", " ", "closed deals shown as uncontacted"),
    ("metrics.py", "if t.get(\"completed\") or not due or due >= now:", "if not due or due >= now:", "done tasks overdue"),
    ("metrics.py", "and not followed:", ":", "followed quotes still listed"),
    ("metrics.py", "if uid and within(closed_at, month_start, day):", "if uid:", "last month counted"),
    ("metrics.py", "\"conversion_percent\": round(100 * m[\"won\"] / closed)", "\"conversion_percent\": round(100 * m[\"won\"] / (closed + 1))", "conversion wrong"),
    ("metrics.py", "return digits[-9:] if len(digits) >= 9 else \"\"", "return digits", "phone formats not matched"),
    ("metrics.py", "and not c.get(\"dnd\") and (now - created).days", "and (now - created).days", "do not call offered"),
    ("metrics.py", "return found if found.is_finite() and found >= 0 else None", "return found", "negative size accepted"),
    ("report.py", "cell.data_type = \"s\"", "pass", "formula stays live"),
    ("report.py", "{html.escape(show(row.get(key)))}", "{show(row.get(key))}", "page not escaped"),
    ("ghl.py", "if error.code in (429, 500, 502, 503, 504) and attempt < self.retries:", "if False:", "no retry"),
    ("ghl.py", "if len(rows) < PAGE or not cursor[1] or cursor in cursors:", "if True:", "only first page"),
    ("ghl.py", "if needs_detail(o) else o", "if False else o", "no detail read for kW"),
]


def main():
    caught = 0
    for name, old, new, label in MUTANTS:
        with tempfile.TemporaryDirectory() as folder:
            for path in HERE.glob("*.py"):
                shutil.copy(path, folder)
            target = Path(folder) / name
            text = target.read_text(encoding="utf-8")
            if text.count(old) != 1:
                print(f"STALE   {label}: the line it breaks is not there exactly once")
                return 1
            target.write_text(text.replace(old, new), encoding="utf-8")
            run = subprocess.run([sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", "test_salesreport.py"],
                                 cwd=folder, capture_output=True, timeout=120)
            survived = run.returncode == 0
            caught += not survived
            print(("SURVIVED" if survived else "caught  ") + f" {label}")
    print(f"{caught}/{len(MUTANTS)} mutants caught")
    return 0 if caught == len(MUTANTS) else 1


if __name__ == "__main__":
    sys.exit(main())
