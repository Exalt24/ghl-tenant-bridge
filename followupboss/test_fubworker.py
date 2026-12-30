"""The sign-in page and its Worker, run in Node against the stand-in from test_fubkit."""
import copy
import json
import urllib.error
import urllib.parse
import urllib.request
import fubkit
from test_fubkit import BUILT_PLANS, PLAN, STAND_IN_PLANS, Servers, status_of, visit


class WorkerTests(Servers):
    def post(self, url, fields, path="/signin?listing=12-sample-street"):
        return fubkit.post_form(url + path, fields)

    def test_an_unticked_box_starts_nothing(self):
        url = self.worker()
        self.assertEqual(self.post(url, visit(consent="")), 200)
        self.assertEqual(self.state.applied, [])
        self.assertEqual(self.state.events[0]["source"], "Open house QR (no follow up)")
        self.assertEqual(self.state.person("sam@example.com")["customConsentBasis"], "none")
        self.assertIn("email and text no", self.state.events[0]["message"])

    def test_each_box_starts_only_its_own_plan(self):
        url = self.worker()
        self.post(url, visit())
        self.assertEqual(self.state.plans_of("sam@example.com"), [(10, "Running")])
        self.post(url, visit(voicemail="yes"))
        self.post(url, visit(voicemail="yes"))
        self.assertEqual(self.state.plans_of("sam@example.com"), [(10, "Running"), (11, "Running")])
        self.assertEqual(self.state.person("sam@example.com")["customConsentBasis"],
                         "express: email, text, voicemail")

    def test_voicemail_without_a_phone_is_not_started(self):
        url = self.worker()
        self.post(url, visit(consent="", voicemail="yes", phone=""))
        self.assertEqual(self.state.applied, [])

    def test_a_later_visit_without_a_tick_keeps_the_consent_on_file(self):
        url = self.worker()
        self.post(url, visit())
        self.post(url, visit(consent=""))
        self.assertEqual(self.state.person("sam@example.com")["customConsentBasis"], "express: email, text")

    def test_the_demo_page_refuses_a_real_person(self):
        url = self.worker()
        self.assertEqual(self.post(url, visit(email="sam@realmail.org")), 400)
        self.assertEqual(self.post(url, visit(phone="416-234-5678")), 400)
        self.assertEqual(self.post(url, {"contact": "sam@realmail.org"}, "/unsubscribe"), 400)
        self.assertEqual(self.state.writes, [])

    def test_switched_off_demo_takes_a_real_address(self):
        url = self.worker(DEMO="0")
        self.assertEqual(self.post(url, visit(email="sam@realmail.org", phone="416-234-5678")), 200)
        self.assertEqual(len(self.state.people), 1)

    def test_bad_forms_and_robots_reach_nothing(self):
        url = self.worker()
        self.assertEqual(self.post(url, visit(email="sam")), 400)
        self.assertEqual(self.post(url, visit(phone="12345")), 400)
        self.assertEqual(self.post(url, visit(leave_blank="Acme")), 200)
        self.assertEqual(self.post(url, visit(last_name="x" * 11_000)), 400)
        self.assertEqual(self.post(url, visit(), "/signin?listing=nope"), 404)
        self.assertEqual(self.state.writes, [])

    def test_too_many_tries_are_turned_away(self):
        url = self.worker(LIMIT_AFTER="1")
        self.assertEqual(self.post(url, visit()), 200)
        self.assertEqual(self.post(url, visit(email="two@example.com")), 429)
        self.assertEqual(len(self.state.people), 1)

    def test_the_visitor_is_told_when_nothing_saved(self):
        url = self.worker(BREAK_DB="1")
        self.state.down = True
        self.assertEqual(self.post(url, visit()), 502)

    def test_being_told_to_wait_still_saves_the_visitor(self):
        url = self.worker()
        self.state.busy = 2
        self.assertEqual(self.post(url, visit()), 200)
        self.assertEqual(self.state.plans_of("sam@example.com"), [(10, "Running")])

    def test_an_archived_lead_source_stops_there(self):
        url = self.worker()
        self.state.archived = True
        self.assertEqual(self.post(url, visit()), 200)
        self.assertEqual(self.state.applied, [])
        # Nothing to try again either: the account was asked to ignore this source.
        with urllib.request.urlopen(url + "/__sql", data=b"SELECT * FROM queue", timeout=30) as reply:
            self.assertEqual(json.loads(reply.read()), [])

    def test_a_plan_not_built_is_said_on_the_person(self):
        url = self.worker(STAND_IN="0")
        self.assertEqual(self.post(url, visit()), 200)
        self.assertEqual(self.state.applied, [])
        self.assertIn("Follow up not started", self.state.person("sam@example.com")["tags"])

    def test_the_built_plan_is_used_once_it_exists(self):
        self.state.action_plans = STAND_IN_PLANS + BUILT_PLANS
        url = self.worker(STAND_IN="0")
        self.post(url, visit())
        self.assertEqual(self.state.plans_of("sam@example.com"), [(50, "Running")])

    def test_unsubscribing_by_phone_pauses_and_stays_that_way(self):
        url = self.worker()
        self.post(url, visit(voicemail="yes"))
        self.assertEqual(self.post(url, {"contact": "+1 (416) 555-0150"}, "/unsubscribe"), 200)
        person = self.state.person("sam@example.com")
        self.assertEqual((person["customConsentBasis"], "Unsubscribed" in person["tags"]), ("withdrawn", True))
        self.post(url, visit(voicemail="yes"))
        self.assertEqual({s for _, s in self.state.plans_of("sam@example.com")}, {"Paused"})
        self.assertEqual(self.state.person("sam@example.com")["customConsentBasis"], "withdrawn")

    def test_an_unknown_address_gets_the_same_answer(self):
        url = self.worker()
        self.assertEqual(self.post(url, {"contact": "nobody@example.com"}, "/unsubscribe"), 200)
        self.assertEqual(self.state.writes, [])

    def test_the_page_says_who_is_asking_and_ticks_nothing(self):
        url = self.worker()
        with urllib.request.urlopen(url + "/signin?listing=12-sample-street", timeout=30) as reply:
            page = reply.read().decode()
        for needed in ("100 Sample Street, Sampleton", fubkit.fill(PLAN["consent_wording"]["voicemail"], PLAN),
                       'href="/unsubscribe"'):
            self.assertIn(needed, page)
        self.assertNotIn("checked", page)


class FormTests(Servers):
    SIGNIN = "/signin?listing=12-sample-street"

    def answer(self, url, fields):
        try:
            with urllib.request.urlopen(url, data=urllib.parse.urlencode(fields).encode(), timeout=30) as reply:
                return reply.status, reply.read().decode()
        except urllib.error.HTTPError as error:
            with error:
                return error.code, error.read().decode()

    def test_a_voicemail_only_tick_keeps_off_the_source_that_texts(self):
        url = self.worker() + self.SIGNIN
        self.answer(url, visit(consent="", voicemail="yes"))
        self.assertEqual(self.state.events[-1]["source"], "Open house QR (voicemail only)")
        self.assertEqual(self.state.plans_of("sam@example.com"), [(11, "Running")])
        self.answer(url, visit(voicemail="yes"))
        self.assertEqual(self.state.events[-1]["source"], "Open house QR")

    def test_a_visitor_with_an_agent_is_not_followed_up(self):
        url = self.worker() + self.SIGNIN
        self.assertEqual(self.answer(url, visit(has_agent="yes", voicemail="yes"))[0], 200)
        person = self.state.person("sam@example.com")
        self.assertEqual(self.state.applied, [])
        self.assertIn("Has an agent", person["tags"])
        self.assertEqual(self.state.events[-1]["source"], "Open house QR (no follow up)")
        self.assertEqual(person["customConsentBasis"], "none")

    def test_saying_they_have_an_agent_pauses_what_was_running_and_a_new_tick_clears_it(self):
        url = self.worker() + self.SIGNIN
        self.answer(url, visit())
        self.answer(url, visit(consent="", has_agent="yes"))
        self.assertEqual(self.state.plans_of("sam@example.com"), [(10, "Paused")])
        self.answer(url, visit(consent=""))
        self.assertIn("Has an agent", self.state.person("sam@example.com")["tags"])
        self.answer(url, visit())
        self.assertNotIn("Has an agent", self.state.person("sam@example.com")["tags"])
        self.assertIn("Open house", self.state.person("sam@example.com")["tags"])

    def test_an_error_gives_the_form_back_filled_in(self):
        url = self.worker() + self.SIGNIN
        status, page = self.answer(url, visit(first_name='Sam "<b>', phone="123", has_agent="yes"))
        self.assertEqual(status, 400)
        self.assertIn("ten digit phone", page)
        self.assertIn('value="Sam &#34;&#60;b&#62;"', page)
        self.assertIn('value="sam@example.com"', page)
        self.assertIn("name=has_agent value=yes checked", page)
        self.assertNotIn("name=voicemail value=yes checked", page)
        status, page = self.answer(url.replace(self.SIGNIN, "/unsubscribe"), {"contact": "123"})
        self.assertEqual(status, 400)
        self.assertIn('value="123"', page)
        status, page = self.answer(url, visit(last_name="x" * 11_000))
        self.assertIn('href="%s"' % self.SIGNIN, page)

    def test_a_web_address_is_not_a_name(self):
        url = self.worker() + self.SIGNIN
        for name in ({"first_name": "http://spam.test"}, {"last_name": "buy at www.spam"}, {"first_name": "win.com"}):
            self.assertEqual(self.answer(url, visit(**name))[0], 400)
        self.assertEqual(self.state.writes, [])

    def test_the_hidden_field_has_a_name_browsers_do_not_fill_and_is_logged(self):
        base = self.worker()
        with urllib.request.urlopen(base + self.SIGNIN, timeout=30) as reply:
            page = reply.read().decode()
        self.assertNotIn("name=company", page)
        self.assertIn("name=leave_blank", page)
        self.answer(base + self.SIGNIN, visit(leave_blank="x"))
        with urllib.request.urlopen(base + "/__logs", timeout=30) as reply:
            self.assertIn("hidden field was filled", reply.read().decode())
        self.assertEqual(self.state.writes, [])

    def test_the_form_and_the_privacy_page_say_who_keeps_what_and_where(self):
        base = self.worker()
        with urllib.request.urlopen(base + self.SIGNIN, timeout=30) as reply:
            page = reply.read().decode()
        self.assertIn("may store them in the United States", page)
        self.assertIn('href="/privacy"', page)
        with urllib.request.urlopen(base + "/privacy", timeout=30) as reply:
            page = reply.read().decode()
        for needed in ("Sample Brokerage", PLAN["privacy"]["retention"], "United States", "hello@example.com"):
            self.assertIn(needed, page)

    def test_a_code_works_only_during_its_open_house(self):
        for window, expected in ((("2020-01-01T13:00:00-05:00", "2020-01-01T16:00:00-05:00"), 403),
                                 (("2999-01-01T13:00:00-05:00", "2999-01-01T16:00:00-05:00"), 403),
                                 (("2020-01-01T13:00:00-05:00", "2999-01-01T16:00:00-05:00"), 200)):
            plan = copy.deepcopy(PLAN)
            plan["listings"][0]["open"] = dict(zip(("from", "to"), window))
            url = self.worker(plan) + self.SIGNIN
            self.assertEqual(status_of(url), expected, window)
            self.assertEqual(self.answer(url, visit())[0], expected, window)
        self.assertEqual(len(self.state.people), 1)

    def test_an_open_window_has_to_make_sense(self):
        for window in ({"from": "2027-01-01T16:00:00-05:00", "to": "2027-01-01T13:00:00-05:00"},
                       {"from": "2027-01-01T13:00:00", "to": "2027-01-01T16:00:00"}, {"from": "today"}):
            plan = copy.deepcopy(PLAN)
            plan["listings"][0]["open"] = window
            self.assertIn("needs open from and to", " ".join(fubkit.check(plan)))
        plan = copy.deepcopy(PLAN)
        plan["daily_cap"] = 0
        self.assertIn("daily_cap", " ".join(fubkit.check(plan)))

    def test_the_day_has_a_cap(self):
        plan = copy.deepcopy(PLAN)
        plan["daily_cap"] = 2
        url = self.worker(plan) + self.SIGNIN
        self.assertEqual([self.answer(url, visit(email="v%d@example.com" % n))[0] for n in range(4)],
                         [200, 200, 429, 429])
        self.assertEqual(len(self.state.people), 2)

    def test_two_records_on_one_email_are_both_looked_at(self):
        for tags in ([], ["Unsubscribed"]):
            self.state.add_person(emails=[{"value": "sam@example.com"}], tags=list(tags))
        url = self.worker() + self.SIGNIN
        self.answer(url, visit())
        self.assertEqual(self.state.applied, [])


if __name__ == "__main__":
    unittest.main()
