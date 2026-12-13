from __future__ import annotations

import pytest

from outbound.triage import CATEGORIES, classify, strip_quoted


def cat(body="", subject="Re: hello", **kw):
    return classify(subject=subject, body=body, **kw).category


def test_positive_control_a_plain_yes_is_interested_and_a_plain_no_is_not():
    assert cat("Yes, this sounds good. Can we talk Thursday?") == "interested"
    assert cat("No thanks, we are all set.") == "not_interested"


@pytest.mark.parametrize(
    "body,expected",
    [
        ("Please unsubscribe me.", "unsubscribe"),
        ("remove me from your list", "unsubscribe"),
        ("Take me off this list. Not interested.", "unsubscribe"),
        ("Do not contact me again", "unsubscribe"),
        ("Stop emailing me", "unsubscribe"),
        ("I'm out of the office until Monday 14th with limited access to email.", "out_of_office"),
        ("I am currently away on vacation and will return on 3 Jan.", "out_of_office"),
        ("Not interested.", "not_interested"),
        ("We are not a good fit right now, thanks", "not_interested"),
        ("You have the wrong person", "not_interested"),
        ("Tell me more about pricing", "interested"),
        ("Sounds interesting, how much is it?", "interested"),
        ("Let's schedule a call next week", "interested"),
        ("Please send over some information", "interested"),
        ("Thanks for the note.", "review"),
        ("", "review"),
    ],
)
def test_each_category_from_its_typical_wording(body, expected):
    assert cat(body) == expected


def test_not_interested_is_checked_before_interested_so_a_refusal_never_reads_as_a_yes():
    assert cat("I'm not interested at this time, but thanks") == "not_interested"
    assert cat("Not interested, though your site looks interesting") == "not_interested"


def test_an_unsubscribe_wins_over_everything_else_because_a_suppression_is_the_safe_outcome():
    assert cat("I'm interested but please remove me from the list") == "unsubscribe"


def test_a_bounce_is_recognised_by_sender_or_subject_before_the_body_is_read():
    assert cat("unsubscribe", sender="MAILER-DAEMON@mail.example.com") == "bounce"
    assert cat("", subject="Undeliverable: hello") == "bounce"
    assert cat("yes", subject="Delivery Status Notification (Failure)") == "bounce"
    assert cat("", sender="postmaster@x.com") == "bounce"


def test_an_instantly_auto_reply_flag_is_out_of_office_whatever_the_words():
    assert cat("Yes please call me", is_auto_reply=True) == "out_of_office"


def test_the_footer_of_our_own_cold_email_quoted_in_a_reply_never_unsubscribes_the_lead():
    quoted = "Sounds good, send the proposal.\n\nOn Mon, 7 Dec 2026 at 10:00, Sam <sam@us.com> wrote:\n> Hi Ann,\n> If you do not want these, reply unsubscribe.\n"
    assert strip_quoted(quoted) == "Sounds good, send the proposal."
    assert cat(quoted) == "interested"
    gt_only = "Yes\n> reply unsubscribe to stop"
    assert cat(gt_only) == "interested"
    original = "Sure, let's talk.\n\n-----Original Message-----\nFrom: sam@us.com\nIf you want to stop, unsubscribe here"
    assert cat(original) == "interested"
    assert cat("Sent from my iPhone", ) == "review"


def test_the_label_from_instantly_is_used_only_when_no_rule_matched():
    assert cat("Thanks.", instantly_label=1) == "interested"
    assert cat("Thanks.", instantly_label=2) == "interested"
    assert cat("Thanks.", instantly_label=-1) == "not_interested"
    assert cat("Thanks.", instantly_label=0) == "out_of_office"
    assert cat("Thanks.", instantly_label=-3) == "review"
    assert cat("Not interested.", instantly_label=1) == "not_interested"


def test_the_decision_names_the_rule_that_made_it_and_every_category_is_declared():
    c = classify(subject="x", body="please unsubscribe me")
    assert c.category == "unsubscribe" and c.rule
    assert {"interested", "not_interested", "out_of_office", "unsubscribe", "bounce", "review"} == set(CATEGORIES)
