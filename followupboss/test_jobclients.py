"""What happens to the running plans when a lead becomes a past client or a listing client. Needs Node 22 or later."""
import itertools
import unittest

from test_job import BUYER, Job, LISTING, OPEN_HOUSE, OTHER, PAST, ago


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
                                       customConsentDate=ago(800))
        for person in (live, lapsed):
            self.state.enrol(person, PAST, date=ago(0))
        self.run_job()
        self.assertEqual((live["customConsentBasis"], live["customConsentDate"]), ("implied business", ago(0)))
        self.assertEqual(self.statuses(live)[PAST], "Running")
        self.assertEqual(lapsed["customConsentBasis"], "implied inquiry")
        self.assertEqual(self.statuses(lapsed)[PAST], "Paused")

    # CLASS-TABLE: what the age of the inquiry and an old answer do to the plan that starts when a lead becomes a client.
    # Twenty of them are more than one run has room for, so it also holds that nobody is paused while still waiting.
    def test_a_client_plan_runs_unless_the_inquiry_is_older_than_a_purchase_counts_for(self):
        cases = list(itertools.product((("Past Client", PAST), ("Active Listing", LISTING)),
                                       (90, 210, 400, 728, 800), ((), ("Has an agent",))))
        people = []
        for (stage, plan), age, tags in cases:
            person = self.state.add_person(stage=stage, tags=list(tags), customConsentBasis="implied inquiry",
                                           customConsentDate=ago(age))
            self.state.enrol(person, plan, date=ago(0))
            people.append(person)
        for _ in range(8):
            self.run_job()
        for person, ((stage, plan), age, tags) in zip(people, cases):
            with self.subTest(stage=stage, age=age, tags=tags):
                self.assertEqual(self.statuses(person)[plan], "Running" if age < 730 else "Paused")
                self.assertEqual(person["customConsentBasis"], "implied business" if age < 730 else "implied inquiry")
                self.assertNotIn("Has an agent", person["tags"])

    # CLASS-TABLE: basis on file x age of its date x stage, with the client plan started today or 60 days ago.
    # Recorded, dated the start: nothing on file; an inquiry or purchase within 730 days of the start; any purchase
    # when listing. Never over a no, a yes or the Unsubscribed tag.
    def test_what_a_client_plan_records_for_each_basis_age_and_stage(self):
        express = "express: email, text"
        cases = list(itertools.product(
            ("", "none", "implied inquiry", "implied business", express, "withdrawn", "opted out"),
            (90, 760, 800), (("Past Client", PAST), ("Active Listing", LISTING)), (0, 60)))
        people = []
        for basis, age, (stage, plan), started in cases:
            fields = {"stage": stage}
            if basis == "opted out":
                fields.update(tags=["Unsubscribed"], customConsentBasis="implied business",
                              customConsentDate=ago(age))
            elif basis:
                fields["customConsentBasis"] = basis
                if basis != "none":
                    fields["customConsentDate"] = ago(age)
            person = self.state.add_person(**fields)
            self.state.enrol(person, plan, date=ago(started))
            people.append((person, person.get("customConsentBasis") or "", person.get("customConsentDate")))
        for _ in range(10):
            self.run_job()
        for (person, was, dated), (basis, age, (stage, plan), started) in zip(people, cases):
            recent = age - started <= 730
            recorded = (basis == ""
                        or basis == "implied inquiry" and recent
                        or basis == "implied business" and (stage == "Active Listing" or recent))
            runs = recorded or basis in ("none", express)
            with self.subTest(basis=basis, age=age, stage=stage, started=started):
                self.assertEqual((person.get("customConsentBasis") or "", person.get("customConsentDate"),
                                  self.statuses(person)[plan]),
                                 ("implied business" if recorded else was, ago(started) if recorded else dated,
                                  "Running" if runs else "Paused"))

    def test_clients_one_run_has_no_room_for_are_not_paused_while_they_wait(self):
        people = [self.state.add_person(stage="Past Client", tags=["Has an agent"],
                                        customConsentBasis="express: email, text") for _ in range(30)]
        for person in people:
            self.state.enrol(person, PAST)
        for _ in range(6):
            self.run_job()
        self.assertEqual({self.statuses(person)[PAST] for person in people}, {"Running"})
        self.assertEqual([person["tags"] for person in people], [[]] * 30)

    def test_an_agent_answer_given_after_the_client_plan_started_still_pauses_it(self):
        person = self.state.add_person(stage="Past Client", customConsentBasis="express: email, text")
        self.state.enrol(person, PAST)
        self.run_job()
        person["tags"] = ["Has an agent"]
        self.run_job()
        self.assertEqual((self.statuses(person)[PAST], person["tags"]), ("Paused", ["Has an agent"]))


if __name__ == "__main__":
    unittest.main()
