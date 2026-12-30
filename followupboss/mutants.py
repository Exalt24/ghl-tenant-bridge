"""Each guard in openhouse.py, fubkit.py and worker.mjs is broken on purpose, and the tests have to go red."""
import pathlib
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor

HERE = pathlib.Path(__file__).parent
FILES = ("openhouse.py", "test_openhouse.py", "fubkit.py", "test_fubkit.py", "worker.mjs", "plan.json",
         "BUILD_SHEET.md", "qr")
MUTANTS = {
    "openhouse.py": {
        "consent is not checked": ('if visit.get("consent") != "yes":', "if False:"),
        "a second sign-in restarts the plan": ('if on_plan(client, person_id, listing["action_plan_id"]):',
                                               "if False:"),
        "only the first page of plans is read": ('if not rows or offset >= body["_metadata"]["total"]:', "if True:"),
        "an archived source still looks for a person": ("if status == 204:", "if False:"),
        "a bad email goes through": ('if "@" not in email or not first:', "if False:"),
    },
    "fubkit.py": {
        "a sender may lack an address": ('if not sender.get(field, "").strip():', "if False:"),
        "implied consent never ends": ("if window and days and max(days) > window:", "if False:"),
        "voicemail needs no box": ('if do == "voicemail" and seq["consent"] != "express_voicemail":', "if False:"),
        "an unknown merge field passes": ("if field not in MERGE_FIELDS:", "if False:"),
        "a long text passes": ("if len(longest) > TEXT_LIMIT:", "if False:"),
        "a dry run creates templates": ("if row is None:\n                if write:", "if row is None:\n                if True:"),
        "an unchanged template is written again": ("if same(wanted, row):", "if False:"),
        "only the first page of templates is read": ('if not page or len(rows) >= body["_metadata"]["total"]:',
                                                     "if True:"),
        "a wait is not obeyed": ("if error.code != 429 or attempt == 5:", "if True:"),
        "the text merge uses the email's field name": ('"templateId": template_id, "personId": person_id,',
                                                       '"templateId": template_id, "mergePersonId": person_id,'),
        "a restored lead stays paused": ("        resume(api, row[\"id\"])\n", "        pass\n"),
        "retire takes untagged people": ('if TEST_TAG in row.get("tags", []) and row.get("stage") != "Trash":',
                                         'if row.get("stage") != "Trash":'),
    },
    "worker.mjs": {
        "no tick still starts a follow up": ("const start = (follow || voicemail) && !optedOut;",
                                             "const start = !optedOut;"),
        "an unsubscribe is forgotten": ("const start = (follow || voicemail) && !optedOut;",
                                        "const start = follow || voicemail;"),
        "voicemail needs no tick": ('if (!(seq.consent === "express_voicemail" ? voicemail : follow)) continue;',
                                    "if (!(follow || voicemail)) continue;"),
        "a second sign-in restarts the plan": ("if (!rows.some((row) => row.actionPlanId === id)) {", "if (true) {"),
        "a real person gets into the demo": ('if (env.DEMO === "1" && (!demoEmail(email) || (phone && !demoPhone(phone)))) {',
                                             "if (false) {"),
        "anyone real can be unsubscribed from the demo": (
            'if (env.DEMO === "1" && !(byEmail ? demoEmail(value) : demoPhone(value))) {', "if (false) {"),
        "a robot is saved": ('if (signin && form.get("company")) return done;', ""),
        "no limit on tries": ("if (!success) return", "if (false) return"),
        "a huge form is read": ("if (!text || text.length > MAX_BODY)", "if (!text)"),
        "an archived source goes on": ("if (sent.status === 204)", "if (false)"),
        "a busy answer is not retried": ("if (response.status === 429 && attempt < 2) {", "if (false) {"),
        "a missing plan is said to nobody": ("if (missing) await", "if (false) await"),
        "a ready made plan is used in a real account": ('env.STAND_IN === "1" ? plans.get', "true ? plans.get"),
        "unsubscribing leaves plans running": ('rows.filter((r) => r.status === "Running")', "[]"),
        "consent on file is overwritten": ("} else if (!known) {", "} else {"),
    },
}


def run(job):
    target_name, name, (old, new) = job
    test = "test_openhouse" if target_name == "openhouse.py" else "test_fubkit"
    with tempfile.TemporaryDirectory() as folder:
        for file in FILES:
            source = HERE / file
            (shutil.copytree if source.is_dir() else shutil.copy)(source, pathlib.Path(folder, file))
        target = pathlib.Path(folder, target_name)
        text = target.read_text(encoding="utf-8")
        if text.count(old) != 1:
            return name + " (the line to break was not found once)"
        target.write_text(text.replace(old, new), encoding="utf-8")
        done = subprocess.run([sys.executable, "-m", "unittest", "-f", test], cwd=folder,
                              capture_output=True, timeout=300)
        return name if done.returncode == 0 else None


def main():
    jobs = [(target, name, change) for target, group in MUTANTS.items() for name, change in group.items()]
    with ThreadPoolExecutor(max_workers=4) as pool:
        survived = [name for name in pool.map(run, jobs) if name]
    print("%d of %d mutants caught" % (len(jobs) - len(survived), len(jobs)))
    for name in survived:
        print("survived: " + name)
    return 1 if survived else 0


if __name__ == "__main__":
    sys.exit(main())
