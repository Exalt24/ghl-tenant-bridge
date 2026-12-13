"""HighLevel upsert and opportunity calls, and the routing of classified replies: one outcome per reply id, resumable, at least once with a stored result."""

from __future__ import annotations

import random

import pytest

from outbound.highlevel import HighLevel, Ledger, opportunity_name, route_replies
from outbound.http import VendorError
from outbound.instantly import Reply
from outbound.suppression import Suppression

from .fakes.highlevel import LOCATION, PIPELINE, STAGE

INTERESTED = "Yes, sounds good. Can we talk this week?"
NO = "Not interested, thanks."
STOP = "Please unsubscribe me."


def hl(fake, clock, env, **kw):
    return HighLevel.from_env(token_env="GHL_TOKEN", location_env="GHL_LOCATION", pipeline_env="GHL_PIPELINE", stage_env="GHL_STAGE", base_url=fake.base, env=env, sleep=clock.sleep, **kw)


def reply(i, body=INTERESTED, subject="Re: hello", lead=None, **kw):
    email = lead or f"lead{i}@acme.com"
    base = dict(id=f"r{i}", thread_id=None, lead_email=email, from_email=email, campaign_id="C1", subject=subject, body_text=body, is_auto_reply=False, i_status=None, ai_interest_value=None, timestamp_email="2026-12-13T00:00:00Z")
    base.update(kw)
    return Reply(**base)


# ---- the client ---------------------------------------------------------------------------------------------------------------------------------
def test_a_contact_is_created_then_matched_and_the_upsert_sends_no_tags(ghl_fake, clock, env):
    c = hl(ghl_fake, clock, env)
    first = c.upsert_contact("Ann@Acme.com")
    second = c.upsert_contact("ann@acme.com")
    assert first[1] is True and second == (first[0], False)
    body = ghl_fake.calls("/contacts/upsert")[0]["json"]
    assert body == {"locationId": LOCATION, "email": "Ann@Acme.com", "source": "instantly cold email"} and "tags" not in body


def test_an_upsert_never_wipes_the_tags_an_existing_contact_already_has(ghl_fake, clock, env):
    c = hl(ghl_fake, clock, env)
    cid, _ = c.upsert_contact("ann@acme.com")
    ghl_fake.contacts["ann@acme.com"]["tags"] = ["customer", "vip"]
    assert c.upsert_contact("ann@acme.com")[0] == cid
    assert ghl_fake.contacts["ann@acme.com"]["tags"] == ["customer", "vip"]


def test_every_call_carries_the_bearer_token_and_the_version_header(ghl_fake, clock, env):
    c = hl(ghl_fake, clock, env)
    cid, _ = c.upsert_contact("ann@acme.com")
    c.create_opportunity(cid, "x")
    for call in ghl_fake.requests:
        assert call["headers"]["authorization"] == "Bearer ghl-test-token-0001" and call["headers"]["version"] == "v3"


def test_an_opportunity_is_created_in_the_pipeline_and_stage_with_status_open(ghl_fake, clock, env):
    c = hl(ghl_fake, clock, env)
    cid, _ = c.upsert_contact("ann@acme.com")
    oid, created = c.create_opportunity(cid, "Cold email reply: hello")
    assert created is True and oid.startswith("opp")
    body = ghl_fake.calls("/opportunities/")[0]["json"]
    assert body == {"pipelineId": PIPELINE, "locationId": LOCATION, "name": "Cold email reply: hello", "status": "open", "contactId": cid, "pipelineStageId": STAGE}


def test_a_second_opportunity_for_the_same_contact_returns_the_existing_id_instead_of_failing(ghl_fake, clock, env):
    c = hl(ghl_fake, clock, env)
    cid, _ = c.upsert_contact("ann@acme.com")
    first = c.create_opportunity(cid, "a")
    again = c.create_opportunity(cid, "b")
    assert again == (first[0], False) and len(ghl_fake.opportunities) == 1


def test_a_long_name_is_cut_to_255_so_the_api_accepts_it(ghl_fake, clock, env):
    c = hl(ghl_fake, clock, env)
    cid, _ = c.upsert_contact("ann@acme.com")
    assert c.create_opportunity(cid, "x" * 400)[1] is True
    assert len(ghl_fake.calls("/opportunities/")[0]["json"]["name"]) == 255
    assert len(opportunity_name(reply(1, subject="y" * 400))) > 255  # the cut is the client's job, so a long subject is safe


def test_a_bad_token_is_an_auth_error_a_422_is_a_bad_request_and_a_429_is_waited(ghl_fake, clock, env):
    with pytest.raises(VendorError) as exc:
        hl(ghl_fake, clock, dict(env, GHL_TOKEN="wrong-token-value")).upsert_contact("a@x.com")
    assert exc.value.kind == "auth" and "wrong-token-value" not in str(exc.value)
    ghl_fake.queue("429", "ok")
    assert hl(ghl_fake, clock, env).upsert_contact("b@x.com")[1] is True and clock.sleeps == [1.0]
    with pytest.raises(VendorError) as exc:
        hl(ghl_fake, clock, env).create_opportunity("cid", "")  # the stand-in refuses an empty name, as the page makes name required
    assert exc.value.kind == "bad_request"


def test_a_missing_environment_variable_is_a_config_error_naming_it(ghl_fake, clock, env):
    from outbound.http import ConfigError

    env.pop("GHL_PIPELINE")
    with pytest.raises(ConfigError, match="GHL_PIPELINE"):
        hl(ghl_fake, clock, env)


def test_the_documented_answers_are_what_the_client_reads(ghl_fake):
    import json
    from pathlib import Path

    from outbound.http import Response

    class Canned:
        def __init__(self, status, body):
            self.r = Response(status, {}, json.dumps(body).encode())

        def request(self, *a, **k):
            return self.r

    root = Path(__file__).resolve().parent.parent / "contracts" / "highlevel"
    load = lambda n: json.loads((root / n).read_text(encoding="utf-8"))  # noqa: E731
    c = HighLevel("tok-123456", LOCATION, PIPELINE, base_url="http://127.0.0.1:1", http=Canned(201, load("upsert_response.doc.json")))
    assert c.upsert_contact("a@x.com") == ("seD4PfOuKoVMLkEZqohJ", True)
    c = HighLevel("tok-123456", LOCATION, PIPELINE, base_url="http://127.0.0.1:1", http=Canned(201, load("opportunity_created.doc.json")))
    assert c.create_opportunity("cid", "n") == ("yWQobCRIhRguQtD2llvk", True)
    c = HighLevel("tok-123456", LOCATION, PIPELINE, base_url="http://127.0.0.1:1", http=Canned(400, load("opportunity_duplicate.assumed.json")))
    assert c.create_opportunity("cid", "n") == ("yWQobCRIhRguQtD2llvk", False)
    c = HighLevel("tok-123456", LOCATION, PIPELINE, base_url="http://127.0.0.1:1", http=Canned(400, {"message": "other 400"}))
    with pytest.raises(VendorError):
        c.create_opportunity("cid", "n")


# ---- the ledger ------------------------------------------------------------------------------------------------------------------------------------
def test_a_reply_id_can_be_claimed_only_once_and_the_second_claim_sees_the_first_row():
    ledger = Ledger()
    assert ledger.claim("r1", "interested") is None
    row = ledger.claim("r1", "interested")
    assert row is not None and row[2] == "pending"
    ledger.update("r1", state="done", contact_id="c1")
    assert ledger.get("r1")[2:4] == ("done", "c1") and ledger.counts() == {"done": 1}
    with pytest.raises(ValueError):
        ledger.update("r1", nonsense="x")


# ---- routing -----------------------------------------------------------------------------------------------------------------------------------------
def test_an_interested_reply_becomes_a_contact_and_an_opportunity_and_the_others_do_not(ghl_fake, clock, env):
    c, ledger, sup = hl(ghl_fake, clock, env), Ledger(), Suppression()
    replies = [reply(1), reply(2, NO), reply(3, STOP), reply(4, "", from_email="mailer-daemon@x.com", subject="Undeliverable"), reply(5, "", is_auto_reply=True)]
    s = route_replies(replies, ledger=ledger, suppression=sup, highlevel=c)
    assert s.by_category == {"interested": 1, "not_interested": 1, "unsubscribe": 1, "bounce": 1, "out_of_office": 1}
    assert (s.contacts_created, s.opportunities_created, s.suppressed, s.failed) == (1, 1, 1, 0)
    assert list(ghl_fake.contacts) == ["lead1@acme.com"] and len(ghl_fake.opportunities) == 1
    assert sup.matches("lead3@acme.com") and not sup.matches("lead2@acme.com")
    assert ledger.counts() == {"done": 2, "skipped": 3}


def test_running_the_same_replies_again_does_nothing_at_all(ghl_fake, clock, env):
    c, ledger, sup = hl(ghl_fake, clock, env), Ledger(), Suppression()
    replies = [reply(1), reply(2, STOP)]
    route_replies(replies, ledger=ledger, suppression=sup, highlevel=c)
    calls, effects = len(ghl_fake.requests), ghl_fake.effects
    s = route_replies(replies, ledger=ledger, suppression=sup, highlevel=c)
    assert s.already_done == 2 and s.contacts_created == s.opportunities_created == s.suppressed == 0
    assert len(ghl_fake.requests) == calls and ghl_fake.effects == effects


def test_the_ledger_survives_a_restart_because_it_is_a_file(ghl_fake, clock, env, tmp_path):
    path = tmp_path / "routed.db"
    c, sup = hl(ghl_fake, clock, env), Suppression()
    ledger = Ledger(path)
    route_replies([reply(1)], ledger=ledger, suppression=sup, highlevel=c)
    ledger.close()
    calls = len(ghl_fake.requests)
    again = Ledger(path)
    assert route_replies([reply(1)], ledger=again, suppression=sup, highlevel=c).already_done == 1 and len(ghl_fake.requests) == calls


def test_a_failure_after_the_contact_was_made_resumes_from_that_contact_and_never_upserts_twice(ghl_fake, clock, env):
    c, ledger, sup = hl(ghl_fake, clock, env), Ledger(), Suppression()
    ghl_fake.queue("ok", "500", "500", "500", "500")  # the upsert works, the opportunity fails on every try
    first = route_replies([reply(1)], ledger=ledger, suppression=sup, highlevel=c)
    assert first.failed == 1 and ledger.get("r1")[2:4] == ("failed", ghl_fake.contacts["lead1@acme.com"]["id"]) and ghl_fake.opportunities == {}
    second = route_replies([reply(1)], ledger=ledger, suppression=sup, highlevel=c)
    assert second.resumed == 1 and second.opportunities_created == 1 and second.failed == 0
    assert len(ghl_fake.calls("/contacts/upsert")) == 1 and len(ghl_fake.opportunities) == 1 and ledger.get("r1")[2] == "done"


def test_an_opportunity_that_already_exists_when_the_ledger_has_no_memory_is_adopted_not_duplicated(ghl_fake, clock, env):
    c, sup = hl(ghl_fake, clock, env), Suppression()
    route_replies([reply(1)], ledger=Ledger(), suppression=sup, highlevel=c)
    s = route_replies([reply(1)], ledger=Ledger(), suppression=sup, highlevel=c)  # a lost ledger
    assert (s.contacts_matched, s.opportunities_existing, s.opportunities_created) == (1, 1, 0) and len(ghl_fake.opportunities) == 1 and len(ghl_fake.contacts) == 1


def test_two_replies_from_one_lead_make_one_contact_and_one_opportunity_and_both_are_done(ghl_fake, clock, env):
    c, ledger = hl(ghl_fake, clock, env), Ledger()
    s = route_replies([reply(1, lead="ann@acme.com"), reply(2, lead="Ann@Acme.com", subject="Re: second")], ledger=ledger, suppression=Suppression(), highlevel=c)
    assert (len(ghl_fake.contacts), len(ghl_fake.opportunities), s.opportunities_existing) == (1, 1, 1) and ledger.counts() == {"done": 2}


def test_without_highlevel_triage_and_suppression_still_run_and_an_interested_reply_is_skipped_visibly(clock):
    ledger, sup = Ledger(), Suppression()
    s = route_replies([reply(1), reply(2, STOP)], ledger=ledger, suppression=sup, highlevel=None)
    assert s.suppressed == 1 and ledger.get("r1")[2:] == ("skipped", None, None, "no highlevel configured")


def test_a_reply_with_no_lead_address_is_skipped_not_sent_to_highlevel(ghl_fake, clock, env):
    c, ledger = hl(ghl_fake, clock, env), Ledger()
    r = reply(1)
    r = Reply(**{**r.__dict__, "lead_email": ""})
    route_replies([r], ledger=ledger, suppression=Suppression(), highlevel=c)
    assert ledger.get("r1")[5] == "no lead email" and ghl_fake.requests == []


def test_a_bad_token_stops_the_run_and_marks_the_reply_failed_with_auth(ghl_fake, clock, env):
    c, ledger = hl(ghl_fake, clock, dict(env, GHL_TOKEN="wrong-token-value")), Ledger()
    with pytest.raises(VendorError):
        route_replies([reply(1), reply(2)], ledger=ledger, suppression=Suppression(), highlevel=c)
    assert ledger.get("r1")[2:] == ("failed", None, None, "auth") and ledger.get("r2") is None


def test_an_unsubscribe_is_added_to_the_suppression_list_the_cleaner_reads(ghl_fake, clock, env):
    from outbound import hygiene

    sup = Suppression()
    route_replies([reply(1, STOP, lead="Gone+x@Acme.com")], ledger=Ledger(), suppression=sup, highlevel=hl(ghl_fake, clock, env))
    result = hygiene.clean_rows([{"email": "gone@acme.com"}, {"email": "ok@acme.com"}], ["email"], suppression=sup)
    assert [r["email"] for r in result.kept] == ["ok@acme.com"] and result.counts["suppressed"] == 1


@pytest.mark.parametrize("seed", range(50))
def test_property_with_faults_and_reruns_every_interested_lead_ends_with_one_contact_and_one_opportunity(ghl_fake, clock, env, seed):
    rng = random.Random(seed)
    leads = [f"lead{rng.randint(0, 5)}@acme.com" for _ in range(rng.randint(1, 12))]
    bodies = [rng.choice([INTERESTED, INTERESTED, NO, STOP, "Thanks."]) for _ in leads]
    replies = [reply(i, bodies[i], lead=leads[i]) for i in range(len(leads))]
    replies += [rng.choice(replies) for _ in range(rng.randint(0, 4))]  # the same reply id seen again
    ghl_fake.queue(*[rng.choice(["ok", "500", "500", "429"]) for _ in range(rng.randint(0, 30))])
    ledger, sup, c = Ledger(), Suppression(), hl(ghl_fake, clock, env)
    for _ in range(12):
        s = route_replies(replies, ledger=ledger, suppression=sup, highlevel=c)
        if s.failed == 0:
            break
    wanted = {leads[i] for i in range(len(leads)) if bodies[i] == INTERESTED}
    assert set(ghl_fake.contacts) == wanted, "a contact was missed or made for a lead that was not interested"
    assert len(ghl_fake.opportunities) == len(wanted) and {k[0] for k in ghl_fake.opportunities} == {ghl_fake.contacts[e]["id"] for e in wanted}
    assert ghl_fake.effects == 2 * len(wanted), "something was created twice"
    assert {leads[i] for i in range(len(leads)) if bodies[i] == STOP} == {e for e in leads if sup.matches(e)}
    assert set(ledger.counts()) <= {"done", "skipped"} and sum(ledger.counts().values()) == len({r.id for r in replies})
