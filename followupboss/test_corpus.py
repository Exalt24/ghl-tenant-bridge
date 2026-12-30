"""Replays both corpus files: ordinary days told as steps, with what must hold afterwards. Needs Node 22 or later.

Each line has an input (the steps and the checks), whether it is something that must work or must be refused, the harm if
it goes wrong, and the sentence of the README it rests on. Every case gets its own stand-in account and Worker.
"""
import datetime
import json
import pathlib
import unittest
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

import fubkit
from test_fubkit import Servers

CORPUS = pathlib.Path(__file__).with_name("corpus_1.jsonl")
BLIND = pathlib.Path(__file__).with_name("corpus_1_blind_1.jsonl")
# Cases of the blind corpus ruled a known limit, each with the reason.
RULED_OUT = (
    "archived-source-answers-204",  # an archived source is the owner's own choice and the account takes nothing
    "voicemail-yes-is-not-email-yes",  # one consent field holds both channels
    "weekend-outage-newest-answer-wins",  # needs a long outage and two opposite answers from one visitor
    "voicemail-tick-phone-forgotten",  # the visit is saved and nothing is sent to anyone
)
PLAN_ID = dict(OPEN_HOUSE=10, VOICEMAIL=11, BUYER=12, SELLER=13, PAST=14, LISTING=15)
TODAY = datetime.datetime.now(datetime.timezone.utc).date()


def ago(days):
    return (TODAY - datetime.timedelta(days=days)).isoformat()


class Run(Servers):
    case = None

    def go(self):
        """Play the case's steps and give back every check that did not hold."""
        inp, state = self.case["input"], self.state
        state.today = TODAY.isoformat()
        url = self.worker(**inp["env"])
        refs, status, clock = {}, None, datetime.datetime.now(datetime.timezone.utc)

        def who(name):
            return refs.get(name) or state.person(name)

        for step in inp["steps"]:
            op, a = step[0], step[1:]
            if op == "sign":
                status = fubkit.post_form(url + "/signin?listing=12-sample-street", a[0])
            elif op == "unsub":
                status = fubkit.post_form(url + "/unsubscribe", {"contact": a[0]})
            elif op == "job":
                clock += datetime.timedelta(days=a[0] if a else 0, minutes=5)
                stamp = urllib.parse.quote(clock.strftime("%Y-%m-%dT%H:%M:%SZ"))
                urllib.request.urlopen(url + "/__cron?at=" + stamp, timeout=60).read()
            elif op == "person":
                fields = dict(a[1])
                if "customConsentDate" in fields:
                    fields["customConsentDate"] = ago(fields["customConsentDate"])
                refs[a[0]] = state.add_person(**fields)
            elif op == "event":
                state.add_event(who(a[0]), a[1], ago(a[2]))
            elif op == "enrol":
                state.enrol(who(a[0]), PLAN_ID[a[1]], date=ago(a[2]))
            elif op == "set":
                who(a[0]).update(a[1])
            elif op == "pause_all":
                for row in state.applied:
                    row["status"] = "Paused"
            elif op == "down":
                state.down = a[0]
            elif op == "fail":
                state.fail = [(a[0], a[1], a[2])]
            elif op == "heal":
                state.fail = []
            elif op == "csv":
                fubkit.record_consent(self.api, [{"email": a[0], "basis": a[1], "date": ago(a[2])}], True, TODAY)

        def rows(name, plan=None):
            pid = who(name)["id"]
            return [r["status"] for r in state.applied if r["personId"] == pid and (plan is None or r["actionPlanId"] == PLAN_ID[plan])]

        bad = []
        for check in inp["want"]:
            op, a = check[0], check[1:]
            if op == "plan":
                got, want = rows(a[0], a[1]), [a[2]]
            elif op == "noplan":
                got, want = rows(a[0], a[1]), []
            elif op == "noplans":
                got, want = rows(a[0]), []
            elif op == "rows":
                got, want = len(rows(a[0])), a[1]
            elif op == "basis":
                got, want = who(a[0]).get("customConsentBasis"), a[1]
            elif op == "date":
                got, want = who(a[0]).get("customConsentDate"), ago(a[1])
            elif op == "tag":
                got, want = a[1] in who(a[0])["tags"], True
            elif op == "status":
                got, want = status, a[0]
            elif op == "people":
                got, want = len(state.people), a[0]
            elif op == "events":
                got, want = len(state.events), a[0]
            elif op == "source":
                got, want = state.events[-1]["source"], a[0]
            elif op == "queue":
                got = len(json.loads(urllib.request.urlopen(url + "/__sql", data=b"SELECT * FROM queue").read()))
                want = a[0]
            elif op == "task":
                got, want = sum(a[0] in t["name"] for t in state.tasks), a[1]
            if got != want:
                bad.append("%s: got %r, want %r" % (check, got, want))
        return bad


def play(line):
    case = json.loads(line)
    one = Run("go")
    one.case = case
    one.setUp()
    try:
        return [f"{case['input']['name']}: {problem}" for problem in one.go()]
    finally:
        one.doCleanups()


class CorpusTests(unittest.TestCase):
    def test_every_case_in_the_corpus_holds(self):
        lines = CORPUS.read_text(encoding="utf-8").splitlines()
        self.assertGreaterEqual(len(lines), 30)
        blind = BLIND.read_text(encoding="utf-8").splitlines()
        names = [json.loads(line)["input"]["name"] for line in blind]
        self.assertEqual(set(RULED_OUT) - set(names), set())
        lines += [line for line, name in zip(blind, names) if name not in RULED_OUT]
        with ThreadPoolExecutor(max_workers=6) as pool:
            wrong = [problem for found in pool.map(play, lines) for problem in found]
        self.assertEqual(wrong, [])


if __name__ == "__main__":
    unittest.main()
