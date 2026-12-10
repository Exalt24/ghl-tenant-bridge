#!/usr/bin/env python3
# LIFESPAN: permanent
"""
Mutation check for tests/ghl_lead_followup.py: each mutant breaks ONE guard in a temp copy of the module and
tests/ghl_lead_followup.test.py (pointed at the copy with GHL_LEADFU_PATH) must go red. A mutant whose anchor is
not found exactly once is STALE and fails the run, so a reworded line cannot turn this into a quiet pass.

Usage:  python tests/ghl_lead_followup_mutants.py [name filter]
"""
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TARGET = os.path.join(HERE, "ghl_lead_followup.py")

MUTANTS = [
    ("the welcome phrase no longer matches", 'WELCOME_MARK = "thanks for getting in touch"', 'WELCOME_MARK = "no such phrase"'),
    ("the reminder phrase no longer matches", 'REMINDER_MARK = "checking in"', 'REMINDER_MARK = "no such phrase"'),
    ("the first-contact task phrase no longer matches", 'FIRST_TASK_MARK = "call new lead"', 'FIRST_TASK_MARK = "no such phrase"'),
    ("the read back needs no time after the wait", "READ_BACK_MARGIN_SECONDS = 90", "READ_BACK_MARGIN_SECONDS = -100000"),
    ("the measured wait needs no margin", "MEASURED_MARGIN_SECONDS = 30", "MEASURED_MARGIN_SECONDS = -100000"),
    ("the measured wait is ignored", "need = (measured + MEASURED_MARGIN_SECONDS) if measured else", "need = (measured + MEASURED_MARGIN_SECONDS) if False else"),
    ("an inbound message is classified by its words", '    if direction == "inbound":\n        return "inbound"\n', "    pass\n"),
    ("a run with no contacts is accepted", "    if not emails:\n", "    if False:\n"),
    ("two contacts on one email are not noticed", "    if len(set(emails)) != len(emails):", "    if False:"),
    ("an opportunity in another pipeline counts for the lead", 'and o.get("pipeline") == pipeline]', "and True]"),
    ("the opportunity count is not checked", '        if len(opps) != want.get("opportunities", 1):', "        if False:"),
    ("the task count is not checked", '        if len(tasks) != want.get("tasks", 1):', "        if False:"),
    ("the follow-up message count is not checked", '        if len(welcome) != want.get("welcome", 1):', "        if False:"),
    ("a reminder after the stop is not noticed", "            if late:", "            if False:"),
    ("a reminder for a stopped lead is not noticed", '            if reminders and want.get("reminders", 0) == 0:', "            if False:"),
    ("a zero read too early is trusted", "            if first and seen and parse_time(seen)", "            if False and first and seen and parse_time(seen)"),
    ("the control lead's reminder is not required", '            if len(reminders) != want.get("reminders", 1):', "            if False:"),
    ("the text page always says PASS", '"PASS" if not problems else "FAIL"', '"PASS"'),
]


def main():
    only = [a for a in sys.argv[1:] if not a.startswith("-")]
    base = open(TARGET, encoding="utf-8").read()
    bad = ran = 0
    for name, old, new in MUTANTS:
        if only and not any(o.lower() in name.lower() for o in only):
            continue
        if base.count(old) != 1:
            print("STALE    %s (anchor found %d times)" % (name, base.count(old)))
            bad += 1
            continue
        ran += 1
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "ghl_lead_followup.py")
            with open(path, "w", encoding="utf-8", newline="") as fh:
                fh.write(base.replace(old, new))
            env = dict(os.environ, GHL_LEADFU_PATH=path)
            res = subprocess.run([sys.executable, "-I", os.path.join(HERE, "ghl_lead_followup.test.py")],
                                 capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, timeout=120)
            survived = res.returncode == 0
            print("%s %s" % ("SURVIVED" if survived else "caught  ", name))
            bad += survived
    print("GHL LEAD FOLLOW-UP MUTANTS: %s (%d run, %d problem(s))" % ("ALL CAUGHT" if not bad else "PROBLEMS", ran, bad))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
