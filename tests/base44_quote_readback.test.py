#!/usr/bin/env python3
# LIFESPAN: permanent
"""Offline test for the checks in base44_quote_readback.py. A good answer must pass first (positive
control), then each doctored copy must be refused for the right reason, so the read-back cannot go green
on a wrong record. No network, no token."""
import copy
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import base44_quote_readback as r  # noqa: E402

EMAIL = "tomas.quotetwo@example.com"
CONTACT = {"email": EMAIL, "tags": ["base44-quote"], "source": r.SOURCE, "locationId": r.LOC}
NOTES = [{"body": "Quote request from the Cove Harbor Resort calculator.\nRoom: Palm Cove Studio\nNights: 3\nGuests: 2\nEstimated total: $853.44 USD"}]
OPP = {"pipelineId": r.PIPELINE_ID, "contactId": "c1", "status": "open", "monetaryValue": 853.44, "name": "Quote: Palm Cove Studio, 3 nights"}
passed = failed = 0


def expect(label, got, want_empty, needle=""):
    global passed, failed
    ok = (not got) if want_empty else any(needle in p for p in got)
    if ok:
        passed += 1
    else:
        failed += 1
        print("FAIL", label, got)


# positive controls
expect("good contact", r.check_contact(CONTACT, EMAIL), True)
expect("good note", r.check_notes(NOTES, "Palm Cove Studio", 3, 2, "853.44"), True)
expect("good opportunity", r.check_opportunity([OPP], "c1", "Palm Cove Studio", 3, "853.44"), True)

# doctored copies
c = copy.deepcopy(CONTACT); c["tags"] = []
expect("no tag", r.check_contact(c, EMAIL), False, "tag")
c = copy.deepcopy(CONTACT); c["source"] = "Typed by hand"
expect("wrong source", r.check_contact(c, EMAIL), False, "source")
c = copy.deepcopy(CONTACT); c["locationId"] = "someone-else"
expect("wrong location", r.check_contact(c, EMAIL), False, "locationId")
expect("wrong email", r.check_contact(CONTACT, "other@example.com"), False, "email")
expect("note without the total", r.check_notes(NOTES, "Palm Cove Studio", 3, 2, "999.00"), False, "no note")
expect("no notes", r.check_notes([], "Palm Cove Studio", 3, 2, "853.44"), False, "no note")
o = copy.deepcopy(OPP); o["monetaryValue"] = 800
expect("wrong value", r.check_opportunity([o], "c1", "Palm Cove Studio", 3, "853.44"), False, "monetaryValue")
o = copy.deepcopy(OPP); o["status"] = "won"
expect("wrong status", r.check_opportunity([o], "c1", "Palm Cove Studio", 3, "853.44"), False, "status")
o = copy.deepcopy(OPP); o["contactId"] = "c2"
expect("other contact", r.check_opportunity([o], "c1", "Palm Cove Studio", 3, "853.44"), False, "not linked")
expect("duplicate in the pipeline", r.check_opportunity([OPP, OPP], "c1", "Palm Cove Studio", 3, "853.44"), False, "expected 1")
o = copy.deepcopy(OPP); o["pipelineId"] = "another-pipeline"
expect("only another pipeline", r.check_opportunity([o], "c1", "Palm Cove Studio", 3, "853.44"), False, "expected 1")
# an older opportunity from a different pipeline on the same contact must not count
older = copy.deepcopy(OPP); older["pipelineId"] = "zVmAiONr7QJvXHmQB5Af"
expect("older record ignored", r.check_opportunity([older, OPP], "c1", "Palm Cove Studio", 3, "853.44"), True)

print("base44_quote_readback checks: %d of %d passed" % (passed, passed + failed))
sys.exit(0 if failed == 0 else 1)
