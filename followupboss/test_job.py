"""The scheduled job and the retry queue, against the same stand-in account. Needs Node 22 or later.

The last class builds random accounts from a seed and runs the job over them with calls failing and people arriving,
unsubscribing and becoming clients, then holds the result to rules that do not depend on the order things happened.
"""
import copy
import datetime
import json
import random
import unittest
from concurrent.futures import ThreadPoolExecutor
import urllib.parse
import urllib.request

import fubkit
from test_fubkit import BUILT_PLANS, PLAN, STAND_IN_PLANS, Servers, status_of, visit

NOW = datetime.datetime(2026, 12, 31, 12, tzinfo=datetime.timezone.utc)
# Stand-in plan ids, in the plan file's sequence order.
OPEN_HOUSE, VOICEMAIL, BUYER, SELLER, PAST, LISTING = range(10, 16)
LEAD_PLANS = {OPEN_HOUSE, VOICEMAIL, BUYER, SELLER}
OTHER = 99
SIGNIN = "/signin?listing=12-sample-street"
UNSUBSCRIBE = "/unsubscribe"


def ago(days):
    return (NOW.date() - datetime.timedelta(days=days)).isoformat()


class Job(Servers):
    demo = "0"

    def setUp(self):
        super().setUp()
        self.url = self.worker(DEMO=self.demo)
        self.clock = NOW

    def run_job(self, later=0):
        self.clock += datetime.timedelta(days=later, minutes=5)
        stamp = urllib.parse.quote(self.clock.strftime("%Y-%m-%dT%H:%M:%SZ"))
        with urllib.request.urlopen(self.url + "/__cron?at=" + stamp, timeout=120) as reply:
            return json.loads(reply.read())

    def rows(self, query):
        with urllib.request.urlopen(self.url + "/__sql", data=query.encode(), timeout=30) as reply:
            return json.loads(reply.read())

    def store(self, up):
        urllib.request.urlopen(self.url + "/__break?on=%d" % (not up), timeout=30).close()

    def post(self, fields, path=SIGNIN):
        return fubkit.post_form(self.url + path, fields)

    def statuses(self, person):
        return {a["actionPlanId"]: a["status"] for a in self.state.applied if a["personId"] == person["id"]}


class DemoTests(Job):
    demo = "1"

    def test_in_demo_mode_what_is_in_the_account_is_left_alone(self):
        opted_out = self.state.add_person(tags=["Unsubscribed"])
        self.state.enrol(opted_out, BUYER)
        old = self.state.add_person(customConsentBasis="implied inquiry", customConsentDate=ago(400))
        self.state.enrol(old, OTHER)
        lead = self.state.add_person()
        self.state.add_event(lead, "Registration", ago(1))
        done = self.run_job()
        self.assertEqual((self.statuses(opted_out), self.statuses(old)), ({BUYER: "Running"}, {OTHER: "Running"}))
        self.assertFalse(lead.get("customConsentBasis"))
        # The weekly task still shows that the job is running.
        self.assertIs(done["reported"], True)


class PauseTests(Job):
    def test_an_unsubscribed_person_enrolled_again_is_paused(self):
        for mark in ({"tags": ["Unsubscribed"]}, {"customConsentBasis": "withdrawn"}, {"tags": ["Has an agent"]}):
            person = self.state.add_person(**mark)
            self.state.enrol(person, BUYER)
            self.state.enrol(person, OTHER)
            self.run_job()
            self.run_job()
            self.assertEqual(self.statuses(person), {BUYER: "Paused", OTHER: "Paused"}, mark)

    def test_implied_consent_that_ran_out_pauses_and_the_rest_runs_on(self):
        cases = {("implied inquiry", 184): "Paused", ("implied inquiry", 182): "Running",
                 ("implied business", 731): "Paused", ("implied business", 729): "Running",
                 ("express: email, text", 2000): "Running", ("none", 2000): "Running"}
        people = {}
        for basis, age in cases:
            people[basis, age] = self.state.add_person(customConsentBasis=basis, customConsentDate=ago(age))
            self.state.enrol(people[basis, age], BUYER)
        for _ in range(4):
            self.run_job()
        self.assertEqual({case: self.statuses(people[case])[BUYER] for case in cases}, cases)

    def test_a_newer_inquiry_is_looked_for_before_pausing(self):
        person = self.state.add_person(customConsentBasis="implied inquiry", customConsentDate=ago(200))
        self.state.enrol(person, BUYER)
        self.state.add_event(person, date=ago(3))
        # The inquiry pass has already gone past this event, as it can after a restored or imported history.
        self.rows("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        self.rows("INSERT INTO meta VALUES ('events_after', '1000000') RETURNING key")
        self.run_job()
        self.assertEqual(self.statuses(person), {BUYER: "Running"})
        self.assertEqual(person["customConsentDate"], ago(3))

    def test_the_whole_account_is_gone_round_past_the_newest_page(self):
        self.state.page = 2
        people = [self.state.add_person(tags=["Unsubscribed"]) for _ in range(9)]
        for person in people:
            self.state.enrol(person, BUYER)
        for _ in range(8):
            self.run_job()
        self.assertEqual({self.statuses(p)[BUYER] for p in people}, {"Paused"})

    def test_one_run_stays_inside_the_free_limit_and_the_rest_follows(self):
        people = [self.state.add_person(tags=["Unsubscribed"]) for _ in range(120)]
        for person in people:
            self.state.enrol(person, BUYER)
            self.state.add_event(person)
        for number in range(8):
            self.assertLessEqual(self.run_job()["requests"], 45, number)
        self.assertEqual({a["status"] for a in self.state.applied}, {"Paused"})

    def test_one_record_the_account_refuses_does_not_stop_the_others(self):
        stuck, fine = (self.state.add_person(tags=["Unsubscribed"]) for _ in range(2))
        # The list comes newest first, so the refused one is met before the other.
        self.state.enrol(fine, BUYER)
        first = self.state.enrol(stuck, BUYER)
        self.state.fail = [("PUT", "actionPlansPeople/%d" % first["id"], 400)]
        self.run_job()
        self.assertEqual((self.statuses(stuck)[BUYER], self.statuses(fine)[BUYER]), ("Running", "Paused"))


class MoveOnTests(Job):
    def test_becoming_a_client_pauses_the_lead_plans_that_were_running(self):
        for stage, plan in (("Past Client", PAST), ("Active Listing", LISTING)):
            person = self.state.add_person(stage=stage, customConsentBasis="express: email, text")
            self.state.enrol(person, BUYER)
            self.state.enrol(person, OTHER)
            self.state.enrol(person, plan)
            self.state.enrol(person, OPEN_HOUSE)
            self.run_job()
            self.assertEqual(self.statuses(person),
                             {BUYER: "Paused", OTHER: "Running", plan: "Running", OPEN_HOUSE: "Running"}, stage)

    def test_a_plan_the_owner_restarts_is_not_paused_again(self):
        person = self.state.add_person(stage="Past Client", customConsentBasis="express: email, text")
        lead = self.state.enrol(person, BUYER)
        self.state.enrol(person, PAST)
        self.run_job()
        lead["status"] = "Running"
        self.run_job()
        self.assertEqual(lead["status"], "Running")

    def test_a_live_lead_who_becomes_a_client_gets_the_two_year_basis(self):
        live = self.state.add_person(stage="Past Client", customConsentBasis="implied inquiry",
                                     customConsentDate=ago(100))
        lapsed = self.state.add_person(stage="Past Client", customConsentBasis="implied inquiry",
                                       customConsentDate=ago(400))
        for person in (live, lapsed):
            self.state.enrol(person, PAST, date=ago(0))
        self.run_job()
        self.assertEqual((live["customConsentBasis"], live["customConsentDate"]), ("implied business", ago(0)))
        self.assertEqual(self.statuses(live)[PAST], "Running")
        self.assertEqual(lapsed["customConsentBasis"], "implied inquiry")
        self.assertEqual(self.statuses(lapsed)[PAST], "Paused")


class InquiryTests(Job):
    def test_an_inquiry_records_the_basis_and_date_for_old_and_new_contacts(self):
        old = self.state.add_person()
        self.state.add_event(old, "Property Inquiry", ago(400))
        self.state.add_event(old, "Seller Inquiry", ago(20))
        self.run_job()
        new = self.state.add_person()
        self.state.add_event(new, "Registration", ago(0))
        self.run_job()
        self.assertEqual((old["customConsentBasis"], old["customConsentDate"]), ("implied inquiry", ago(20)))
        self.assertEqual((new["customConsentBasis"], new["customConsentDate"]), ("implied inquiry", ago(0)))

    def test_an_open_house_visit_and_a_view_are_not_inquiries(self):
        person = self.state.add_person(customConsentBasis="none")
        self.state.add_event(person, "Visited Open House")
        self.state.add_event(person, "Viewed Property")
        self.run_job()
        self.assertEqual(person["customConsentBasis"], "none")

    def test_what_is_on_file_and_lasts_longer_is_kept(self):
        kept = [{"customConsentBasis": "withdrawn"}, {"tags": ["Unsubscribed"]},
                {"customConsentBasis": "express: email, text"},
                {"customConsentBasis": "implied business", "customConsentDate": ago(10)}]
        people = [self.state.add_person(**on_file) for on_file in kept]
        for person in people:
            self.state.add_event(person)
        before = copy.deepcopy(people)
        self.run_job()
        self.assertEqual(people, before)

    def test_a_record_the_account_refuses_does_not_hold_back_the_next(self):
        stuck, fine = self.state.add_person(), self.state.add_person()
        self.state.add_event(stuck)
        self.state.add_event(fine)
        self.state.fail = [("PUT", "people/%d" % stuck["id"], 400)]
        self.run_job()
        self.assertEqual(fine["customConsentBasis"], "implied inquiry")


class QueueTests(Job):
    def test_a_sign_in_that_fails_is_kept_and_saved_later_without_writing_the_visit_twice(self):
        self.state.fail = [("POST", "actionPlansPeople", 500)]
        self.assertEqual(self.post(visit()), 200)
        self.assertEqual(len(self.rows("SELECT * FROM queue")), 1)
        self.assertEqual(self.state.applied, [])
        self.state.fail = []
        self.run_job()
        self.assertEqual(self.state.plans_of("sam@example.com"), [(OPEN_HOUSE, "Running")])
        self.assertEqual(len(self.state.events), 1)
        self.assertEqual(self.rows("SELECT * FROM queue"), [])

    def test_a_sign_in_made_while_the_account_is_down_arrives_when_it_is_back(self):
        self.state.down = True
        self.assertEqual(self.post(visit()), 200)
        self.state.down = False
        self.run_job()
        self.assertEqual(self.state.plans_of("sam@example.com"), [(OPEN_HOUSE, "Running")])
        self.assertEqual(self.state.person("sam@example.com")["customConsentDate"],
                         datetime.datetime.now(datetime.timezone.utc).date().isoformat())

    def test_an_unsubscribe_that_fails_is_kept_and_applied_later(self):
        self.post(visit())
        self.state.fail = [("PUT", "actionPlansPeople", 500)]
        self.assertEqual(self.post({"contact": "sam@example.com"}, UNSUBSCRIBE), 200)
        self.state.fail = []
        self.run_job()
        self.assertEqual(self.state.plans_of("sam@example.com"), [(OPEN_HOUSE, "Paused")])

    def test_an_unsubscribe_beats_a_sign_in_that_was_still_waiting(self):
        for contact in ("sam@example.com", "4165550150"):
            self.state.people.clear()
            self.state.applied.clear()
            self.state.down = True
            self.post(visit())
            self.state.down = False
            self.assertEqual(self.post({"contact": contact}, UNSUBSCRIBE), 200)
            self.run_job()
            person = self.state.person("sam@example.com")
            self.assertEqual((self.state.applied, person["customConsentBasis"]), ([], "withdrawn"), contact)
            self.assertIn("Unsubscribed", person["tags"])

    def test_after_three_tries_the_person_gets_a_task(self):
        self.state.fail = [("POST", "actionPlansPeople", 500)]
        self.post(visit())
        for _ in range(2):
            self.run_job()
        self.assertEqual([t for t in self.state.tasks if t["name"].startswith("Add by hand")], [])
        for _ in range(3):
            self.run_job()
        tasks = [t for t in self.state.tasks if t["name"].startswith("Add by hand")]
        self.assertEqual(len(tasks), 1)
        self.assertIn("Sam", tasks[0]["name"])
        self.assertIn("sam@example.com 4165550150", tasks[0]["name"])
        self.run_job(later=31)
        self.assertEqual(self.rows("SELECT * FROM queue"), [])

    def test_an_unsubscribe_is_never_given_up(self):
        self.state.fail = [("GET", "people", 500)]
        self.post({"contact": "sam@example.com"}, UNSUBSCRIBE)
        self.state.fail = [("PUT", "people", 500)]
        self.state.add_person(emails=[{"value": "sam@example.com"}])
        for _ in range(3):
            self.run_job()
        self.run_job(later=40)
        self.assertEqual(len(self.rows("SELECT * FROM queue")), 1)
        self.assertTrue(any(t["name"].startswith("Unsubscribe by hand") for t in self.state.tasks))

    def test_when_nothing_can_be_kept_the_visitor_is_told(self):
        self.state.down = True
        self.store(up=False)
        self.assertEqual(self.post(visit()), 502)

    def test_a_store_that_is_down_does_not_stop_a_sign_in_or_an_unsubscribe(self):
        self.store(up=False)
        self.assertEqual(self.post(visit()), 200)
        self.assertEqual(self.post({"contact": "sam@example.com"}, UNSUBSCRIBE), 200)
        self.assertEqual(self.state.plans_of("sam@example.com"), [(OPEN_HOUSE, "Paused")])


class ReportTests(Job):
    def reports(self):
        return [t["name"] for t in self.state.tasks if t["name"].startswith("Open house kit, week to")]

    def test_a_weekly_task_carries_the_counts(self):
        self.run_job()
        self.post(visit())
        self.post(visit(email="two@example.com", phone=""))
        self.post({"contact": "two@example.com"}, UNSUBSCRIBE)
        self.state.add_person(tags=["Follow up not started"])
        self.run_job(later=1)
        self.assertEqual(len(self.reports()), 1)
        self.run_job(later=6)
        self.assertEqual(len(self.reports()), 2)
        self.assertIn("2 sign-ins, 1 unsubscribes, 0 plans paused, 0 consent records, 0 waiting to be saved, "
                      "1 with no plan started.", self.reports()[1])
        self.run_job(later=7)
        self.assertIn("0 sign-ins, 0 unsubscribes", self.reports()[2])
        holders = [p for p in self.state.people if "Kit report" in p["tags"]]
        self.assertEqual(len(holders), 1)
        self.assertEqual({t["personId"] for t in self.state.tasks}, {holders[0]["id"]})

    def test_a_deleted_report_contact_is_made_again(self):
        self.run_job()
        self.state.people.clear()
        self.run_job(later=7)
        self.run_job()
        self.assertEqual(len(self.reports()), 2)


class RandomAccount(Job):
    """One random account: rules that have to hold whatever order things happen in."""

    BASES = [None, "none", "withdrawn", "express: email, text", "implied inquiry", "implied business"]

    def world(self, dice):
        for _ in range(dice.randint(8, 20)):
            basis = dice.choice(self.BASES)
            age = dice.choice([0, 30, 182, 184, 400, 729, 731, 900])
            fields = {"tags": dice.choice([[], [], [], ["Unsubscribed"], ["Has an agent"]]),
                      "stage": dice.choice(["Lead", "Lead", "Lead", "Past Client", "Active Listing"])}
            if basis:
                fields.update(customConsentBasis=basis,
                              customConsentDate=ago(age) if basis.startswith("implied") else None)
            person = self.state.add_person(**fields)
            for plan in dice.sample([OPEN_HOUSE, BUYER, SELLER, PAST, LISTING, OTHER], dice.randint(0, 3)):
                self.state.enrol(person, plan, date=ago(dice.randint(0, 10)))
            if dice.random() < 0.5:
                self.state.add_event(person, dice.choice(["Registration", "Visited Open House"]),
                                     ago(dice.choice([1, 100, 500])))

    def may_send(self, person, events):
        """The rule, written apart from the Worker: the newest inquiry counts whether or not it was recorded."""
        basis = person.get("customConsentBasis") or ""
        if "Unsubscribed" in person["tags"] or "Has an agent" in person["tags"] or basis == "withdrawn":
            return False
        if basis == "implied business":
            return person["customConsentDate"] >= ago(730)
        if basis == "implied inquiry":
            return person["customConsentDate"] >= ago(183)
        return True

    seed = 0

    def lawful(self):
        seed = self.seed
        dice = random.Random(seed)
        state = self.state
        state.page = dice.choice([3, 5, 100])
        self.world(dice)
        # What a no or a yes had on file at the start, which nothing the job does may write over.
        settled = {p["id"]: p.get("customConsentBasis") for p in state.people
                   if "Unsubscribed" in p["tags"] or p.get("customConsentBasis") == "withdrawn"
                   or str(p.get("customConsentBasis")).startswith("express")}
        first_people = list(state.people)
        waiting = []
        for step in range(6):
            # People already there inquire again or become clients, and a rule in the account enrols them again.
            if first_people and dice.random() < 0.6:
                someone = dice.choice(first_people)
                if dice.random() < 0.5:
                    state.add_event(someone, "Registration", ago(dice.choice([0, 200])))
                else:
                    someone["stage"] = dice.choice(["Past Client", "Active Listing"])
                    state.enrol(someone, PAST if someone["stage"] == "Past Client" else LISTING, date=ago(0))
                state.enrol(someone, dice.choice([BUYER, SELLER]), date=ago(0))
            state.fail = []
            if dice.random() < 0.4:
                state.fail = [dice.choice([("PUT", "actionPlansPeople", 500), ("PUT", "people", 500),
                                           ("GET", "events", 500), ("POST", "actionPlansPeople", 500)])]
            email = "new%d-%d@example.com" % (seed, step)
            if dice.random() < 0.5:
                self.assertEqual(self.post(visit(email=email, phone="")), 200)
                waiting.append((email, True))
                if dice.random() < 0.4:
                    self.assertEqual(self.post({"contact": email}, UNSUBSCRIBE), 200)
                    waiting[-1] = (email, False)
            self.assertLessEqual(self.run_job()["requests"], 45, seed)
        state.fail = []
        for _ in range(30):
            self.run_job()
        self.assertEqual(self.rows("SELECT * FROM queue"), [], seed)
        running = {a["personId"] for a in state.applied if a["status"] == "Running"}
        for person in state.people:
            where = "seed %d person %s" % (seed, {k: v for k, v in person.items() if k != "emails"})
            if person["id"] in running:
                self.assertTrue(self.may_send(person, state.events), where)
            if person["id"] in settled:
                self.assertEqual(person.get("customConsentBasis"), settled[person["id"]], where)
        for email, wants in waiting:
            person = state.person(email)
            statuses = [a["status"] for a in state.applied if a["personId"] == person["id"]]
            if wants:
                self.assertEqual(statuses, ["Running"], "seed %d %s" % (seed, email))
            else:
                self.assertNotIn("Running", statuses, "seed %d %s" % (seed, email))
                self.assertEqual(person["customConsentBasis"], "withdrawn", "seed %d %s" % (seed, email))


class RandomAccountTests(unittest.TestCase):
    def test_random_accounts_with_failures_end_up_lawful(self):
        def one(seed):
            case = RandomAccount("lawful")
            case.seed = seed
            return case.run()

        # Each account has its own stand-in and Worker, so they can run side by side.
        with ThreadPoolExecutor(10) as pool:
            results = list(pool.map(one, range(10)))
        self.assertEqual([text for result in results for _, text in result.failures + result.errors], [])
        self.assertEqual(sum(result.testsRun for result in results), 10)


if __name__ == "__main__":
    unittest.main()
