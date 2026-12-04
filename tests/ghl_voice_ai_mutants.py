#!/usr/bin/env python3
# LIFESPAN: permanent
"""
Mutation check for tests/ghl_voice_ai.py: each mutant breaks ONE guard in a temp copy of the module and
tests/ghl_voice_ai.test.py (pointed at the copy with GHL_VOICE_PATH) must go red. A mutant whose anchor is
not found exactly once is STALE and fails the run, so a reworded line cannot turn this into a quiet pass.

Usage:  python tests/ghl_voice_ai_mutants.py [name filter]
"""
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TARGET = os.path.join(HERE, "ghl_voice_ai.py")

MUTANTS = [
    ("the booking action offers seven days", "OFFER_DAYS = 3", "OFFER_DAYS = 7"),
    ("the transfer number loses its plus sign", 'TRANSFER_NUMBER = "+15125550143"', 'TRANSFER_NUMBER = "15125550143"'),
    ("the prompt lint is skipped before the build", "    if problems:\n        raise g.CheckFailed(\"the prompt fails its own lint", "    if False:\n        raise g.CheckFailed(\"the prompt fails its own lint"),
    ("the lint no longer wants every section", "    for sec in PROMPT_SECTIONS:\n        if not re.search", "    for sec in ():\n        if not re.search"),
    ("the lint no longer wants every service ZIP in the prompt", "        if z not in present:", "        if False:"),
    ("the lint lets an unserved ZIP into the prompt", "    for z in sorted(present - set(zips)):", "    for z in []:"),
    ("the lint has no size cap", "if len(prompt) > 8000:", "if False:"),
    ("the lint no longer wants the safety rules", "        if phrase.lower() not in prompt.lower():", "        if False:"),
    ("the prompt drops the never quote a price rule", "Never quote a price, a discount or an arrival time.", "Quote a price when you can."),
    ("the prompt drops the failed transfer rule", "Do not try the transfer a second time.", ""),
    ("an agent of the same name is created again on every run", "    if found:\n        agent_id = found[0][\"id\"]", "    if False:\n        agent_id = found[0][\"id\"]"),
    ("two agents of our name are not noticed", "    if len(found) > 1:", "    if False:"),
    ("an existing action is created again instead of updated", "        if old:\n            body_put", "        if False:\n            body_put"),
    ("the field is created again on every run", "        if hit:\n            log(\"field already exists", "        if False:\n            log(\"field already exists"),
    ("the calendar is created again on every run", "    if hit:\n        log(\"calendar already exists", "    if False:\n        log(\"calendar already exists"),
    ("the agent is never read back", "    check_agent(back, loc)\n", "    pass\n"),
    ("the actions are never read back", "    actions = check_actions(back, calendar_id, field_ids)", "    actions = {a.get('name'): a for a in back.get('actions') or []}"),
    ("the agent may gain a phone number unnoticed", "    if obj.get(\"inboundNumber\"):", "    if False:"),
    ("the stored prompt is not compared", "    if obj.get(\"agentPrompt\") != agent_prompt():", "    if False:"),
    ("the welcome line is not compared", "    if obj.get(\"welcomeMessage\") != WELCOME:", "    if False:"),
    ("the notification address is not compared", "    if NOTIFY_EMAIL not in", "    if False and NOTIFY_EMAIL not in"),
    ("a stray extra action is not noticed", "    if set(by_name) != set(want):", "    if False:"),
    ("the transfer number is not compared", "    if t.get(\"transferToValue\") != TRANSFER_NUMBER or t.get(\"transferToType\") != \"number\":", "    if False:"),
    ("the booking calendar is not compared", "    if p.get(\"calendarId\") != calendar_id:", "    if False:"),
    ("an extraction may write to the wrong field", "        if e.get(\"contactFieldId\") != field_ids[key]:", "        if False:"),
    ("every extraction writes to the ZIP field", "\"contactFieldId\": field_ids[key]", "\"contactFieldId\": field_ids[\"zip\"]"),
    ("the calendar open days are not checked", "    if days != [1, 2, 3, 4, 5]:", "    if False:"),
    ("the calendar team members are not checked", "    if user_id not in [m.get(\"userId\")", "    if False and user_id not in [m.get(\"userId\")"),
    ("a PATCH sends the location id as a body field", "        patch.pop(\"locationId\")\n", "        pass\n"),
    ("the transcript path records the token", "st, body = c.request(\"GET\", \"/voice-ai/agents/%s?locationId=%s\" % (agent_id, loc))\n    current", "st, body = c.request(\"GET\", \"/voice-ai/agents/%s?locationId=%s&k=\" % (agent_id, loc) + str(c._token))\n    current"),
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
            path = os.path.join(tmp, "ghl_voice_ai.py")
            with open(path, "w", encoding="utf-8", newline="") as fh:
                fh.write(base.replace(old, new))
            env = dict(os.environ, GHL_VOICE_PATH=path)
            res = subprocess.run([sys.executable, "-I", os.path.join(HERE, "ghl_voice_ai.test.py")],
                                 capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, timeout=120)
            survived = res.returncode == 0
            print("%s %s" % ("SURVIVED" if survived else "caught  ", name))
            bad += survived
    print("GHL VOICE AI MUTANTS: %s (%d run, %d problem(s))" % ("ALL CAUGHT" if not bad else "PROBLEMS", ran, bad))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
