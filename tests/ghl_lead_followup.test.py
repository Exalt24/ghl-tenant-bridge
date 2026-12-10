# LIFESPAN: permanent
"""Offline test for tests/ghl_lead_followup.py: the checks over a saved lead follow-up run.

It reads the run files that tests/lead_followup_live.py saved under docs/test-runs/ (real sandbox read backs) and
holds them to the job's rules: one opportunity per email, one first-contact task, one follow-up message, a
reminder for the control lead, and no reminder after a reply, a booking or an opt out. Then it doctors copies
of those runs (a second opportunity, a late reminder, a missing reminder on the control) and requires each
doctored copy to fail, so a checker that passes everything cannot pass this test. CI runs it with no token and no
network.

GHL_LEADFU_PATH points the test at a mutated copy of ghl_lead_followup.py (tests/ghl_lead_followup_mutants.py).
"""
import copy
import glob
import importlib.util
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
MODULE = os.environ.get("GHL_LEADFU_PATH") or str(HERE / "ghl_lead_followup.py")
spec = importlib.util.spec_from_file_location("ghl_lead_followup_under_test", MODULE)
lf = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lf)

RUNS = sorted(glob.glob(str(HERE.parent / "docs" / "test-runs" / "*-lead-follow-up-*.json")))
passed = failed = 0


def check(name, cond, detail=""):
    global passed, failed
    if cond:
        passed += 1
    else:
        failed += 1
        print("FAIL  %s %s" % (name, detail))


def load(name):
    for path in RUNS:
        if path.endswith("-lead-follow-up-%s.json" % name):
            return json.loads(Path(path).read_text(encoding="utf-8"))
    raise SystemExit("no saved run named %s under docs/test-runs" % name)


# ---- the saved runs are the positive control -----------------------------------------------------------
NAMES = ["normal", "duplicate", "reply", "booked", "optout-dnd", "optout-tag"]
check("every scenario has a saved run", all(any(p.endswith("-lead-follow-up-%s.json" % n) for p in RUNS) for n in NAMES), str(RUNS))
for n in NAMES:
    run = load(n)
    check("saved run %s passes its own checks" % n, lf.check_run(run) == [], str(lf.check_run(run)))

normal, dup = load("normal"), load("duplicate")
check("the normal run has exactly one opportunity, one task, one welcome and one reminder",
      [len([o for o in normal["opportunities"]]), len(normal["tasks"]),
       len([m for m in normal["messages"] if m["role"] == "welcome"]),
       len([m for m in normal["messages"] if m["role"] == "reminder"])] == [1, 1, 1, 1])
check("the duplicate run submitted the same email three times", len([e for e in dup["events"] if e["what"].startswith("submit")]) == 3)
check("the duplicate run still holds one contact and one opportunity", len(dup["contacts"]) == 1 and len(dup["opportunities"]) == 1)
for n in ["reply", "booked", "optout-dnd", "optout-tag"]:
    run = load(n)
    check("%s: the run has a stop recorded" % n, bool(run["stop"]))
    check("%s: no reminder in the message log" % n, not [m for m in run["messages"] if m["role"] == "reminder"])
    check("%s: the stop came after the follow-up email and before the reminder wait ended" % n,
          bool(run["stop"]) and min(m["at"] for m in run["messages"] if m["role"] == "welcome") < run["stop"]["at"])
check("a stopped lead carries the followup-stopped tag", all("followup-stopped" in load(n)["contacts"][0]["tags"] for n in ["reply", "booked", "optout-dnd", "optout-tag"]))
check("the normal lead is not marked stopped", "followup-stopped" not in normal["contacts"][0]["tags"])


# ---- doctored copies must fail ---------------------------------------------------------------------------
def fails(name, run, word):
    problems = lf.check_run(run)
    check(name, any(word in p for p in problems), str(problems))


r = copy.deepcopy(dup)
extra = copy.deepcopy(r["opportunities"][0])
extra["id"] = "second"
r["opportunities"].append(extra)
fails("a second opportunity for the same email is caught", r, "2 opportunities")

r = copy.deepcopy(dup)
r["opportunities"] = []
fails("a missing opportunity is caught", r, "0 opportunities")

r = copy.deepcopy(dup)
r["opportunities"][0]["pipeline"] = "SOME_OTHER_PIPELINE"
fails("an opportunity in another pipeline does not count as the lead's", r, "0 opportunities")

r = copy.deepcopy(dup)
r["tasks"].append(copy.deepcopy(r["tasks"][0]))
fails("a second first-contact task is caught", r, "2 first-contact tasks")

r = copy.deepcopy(dup)
r["messages"].append(copy.deepcopy([m for m in r["messages"] if m["role"] == "welcome"][0]))
fails("a second follow-up message is caught", r, "2 follow-up messages")

r = copy.deepcopy(dup)
r["contacts"].append(copy.deepcopy(r["contacts"][0]))
fails("the same email as two contacts is caught", r, "duplicate contact")

r = copy.deepcopy(normal)
r["messages"] = [m for m in r["messages"] if m["role"] != "reminder"]
fails("the control lead with no reminder is caught", r, "0 reminders")

r = copy.deepcopy(normal)
r["messages"].append(copy.deepcopy([m for m in r["messages"] if m["role"] == "reminder"][0]))
fails("a doubled reminder on the control is caught", r, "2 reminders")

for n in ["reply", "booked", "optout-dnd", "optout-tag"]:
    stopped = load(n)
    r = copy.deepcopy(stopped)
    reminder = copy.deepcopy([m for m in r["messages"] if m["role"] == "welcome"][0])
    reminder["role"] = "reminder"
    later = lf.parse_time(r["stop"]["at"]).timestamp() + 30
    reminder["at"] = datetime.fromtimestamp(later, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    r["messages"].append(reminder)
    fails("%s: a reminder after the stop is caught" % n, r, "after the")
    r2 = copy.deepcopy(stopped)
    early = copy.deepcopy(reminder)
    early["at"] = [m for m in r2["messages"] if m["role"] == "welcome"][0]["at"]
    r2["messages"].append(early)
    fails("%s: a reminder for a stopped lead is caught even if it went out before the stop" % n, r2, "expected 0")

r = copy.deepcopy(load("reply"))
r["read_back_at"] = [m for m in r["messages"] if m["role"] == "welcome"][0]["at"]
fails("a zero read before the wait could have ended does not count", r, "before the")

r = copy.deepcopy(load("reply"))
r.pop("measured_wait_seconds")
fails("with no measured wait the set wait plus its margin is what a zero must outlast", r, "needed")

check("a saved stopped run records the wait its control lead measured", all(load(n).get("measured_wait_seconds", 0) > 60 for n in ["reply", "booked", "optout-dnd", "optout-tag"]))

r = copy.deepcopy(normal)
r["contacts"] = []
fails("a run with no contacts is refused", r, "no contacts")

# ---- the helpers ---------------------------------------------------------------------------------------------
check("a welcome body is classified as the welcome", lf.classify_message("", "Hi Sam, thanks for getting in touch. We have your enquiry") == "welcome")
check("a reminder body is classified as the reminder", lf.classify_message("", "Hi Sam, just checking in on your enquiry") == "reminder")
check("an inbound message is never an outbound role", lf.classify_message("", "thanks for getting in touch", "inbound") == "inbound")
check("a note with neither phrase is other", lf.classify_message("Opportunity created", "") == "other")
check("a Z time parses as UTC", lf.parse_time("2026-12-10T00:56:59.759Z").utcoffset().total_seconds() == 0)
text = lf.render_text(normal)
check("the text page says PASS for a passing run", "Checks: PASS" in text)
bad = copy.deepcopy(normal)
bad["messages"] = [m for m in bad["messages"] if m["role"] != "reminder"]
check("the text page says FAIL for a failing run", "Checks: FAIL" in lf.render_text(bad))
check("the saved runs hold no token or unsubscribe link", not any(("eyJ" in Path(p).read_text(encoding="utf-8") or "unsubscribe" in Path(p).read_text(encoding="utf-8").lower()) for p in RUNS))
check("every saved address is an invented example.com one", all(c["email"].endswith("@example.com") for p in RUNS for c in json.loads(Path(p).read_text(encoding="utf-8"))["contacts"]))

print("%d checks passed, %d failed" % (passed, failed))
sys.exit(0 if failed == 0 else 1)
