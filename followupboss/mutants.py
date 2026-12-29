"""Each guard in openhouse.py is broken on purpose, and the tests have to go red."""
import pathlib
import shutil
import subprocess
import sys
import tempfile

HERE = pathlib.Path(__file__).parent
MUTANTS = {
    "consent is not checked": ('if visit.get("consent") != "yes":', "if False:"),
    "a second sign-in restarts the plan": ('if on_plan(client, person_id, listing["action_plan_id"]):', "if False:"),
    "only the first page of plans is read": ('if not rows or offset >= body["_metadata"]["total"]:', "if True:"),
    "an archived source still looks for a person": ("if status == 204:", "if False:"),
    "a bad email goes through": ('if "@" not in email or not first:', "if False:"),
}


def main():
    survived = []
    for name, (old, new) in MUTANTS.items():
        with tempfile.TemporaryDirectory() as folder:
            for file in ("openhouse.py", "test_openhouse.py"):
                shutil.copy(HERE / file, folder)
            target = pathlib.Path(folder, "openhouse.py")
            source = target.read_text(encoding="utf-8")
            if source.count(old) != 1:
                survived.append(name + " (the line to break was not found once)")
                continue
            target.write_text(source.replace(old, new), encoding="utf-8")
            run = subprocess.run([sys.executable, "-m", "unittest", "test_openhouse"], cwd=folder,
                                 capture_output=True, timeout=120)
            if run.returncode == 0:
                survived.append(name)
    print("%d of %d mutants caught" % (len(MUTANTS) - len(survived), len(MUTANTS)))
    for name in survived:
        print("survived: " + name)
    return 1 if survived else 0


if __name__ == "__main__":
    sys.exit(main())
