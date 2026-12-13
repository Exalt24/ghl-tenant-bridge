"""Reply triage: one category per reply, from plain rules that anyone can read and change.

Categories: interested, not_interested, out_of_office, unsubscribe, bounce, review (nothing matched, a person should read it).

Order matters and is part of the contract, because one reply can match two rules:
    1. bounce          a mail system wrote it (sender mailer-daemon or postmaster, or a delivery failure subject)
    2. unsubscribe     any request to stop, whatever else the reply says: a suppression is the safe outcome
    3. out_of_office   Instantly flagged it as an automatic reply, or the text says the person is away
    4. not_interested  a refusal, checked before interest so "not interested" never reads as "interested"
    5. interested      a yes, a question about price or a call, a request for more information
    6. the Instantly label, when it has one and no rule matched (1 Interested, 2 Meeting Booked, 3 Meeting Completed, 4 Won -> interested; -1 Not Interested -> not_interested; 0 -> out_of_office)
    7. review

Quoted text (the lines starting with `>` and everything after an `On ... wrote:` line) is removed first, because the footer of our own cold email says
"reply unsubscribe" and would otherwise unsubscribe every lead that answered.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

CATEGORIES = ("interested", "not_interested", "out_of_office", "unsubscribe", "bounce", "review")

_QUOTE_START = re.compile(r"^\s*(on .{5,200} wrote:|-{2,}\s*original message\s*-{2,}|_{5,}|from:\s.+@.+|sent from my )", re.IGNORECASE)
_BOUNCE_SENDER = re.compile(r"^(mailer-daemon|postmaster)@", re.IGNORECASE)
_BOUNCE_SUBJECT = re.compile(r"undeliverable|delivery status notification|mail delivery (failed|subsystem)|returned mail|delivery has failed|could not be delivered", re.IGNORECASE)
_UNSUBSCRIBE = re.compile(
    r"\bunsubscribe\b|\bremove me\b|\btake me off\b|\bstop (emailing|contacting|sending|messaging)\b|\bdo not (email|contact)\b|\bdon'?t (email|contact) me\b|\bopt[ -]?out\b|\bremove (my|this) (email|address)\b|\bno more emails\b",
    re.IGNORECASE,
)
_OUT_OF_OFFICE = re.compile(
    r"out of (the )?office|automatic reply|auto[- ]?reply|autoreply|away from (my )?(email|desk|office)|on (annual )?(leave|vacation|holiday|maternity|paternity)|i am (currently )?(away|travell?ing)|will (be back|return) on|limited access to (my )?email",
    re.IGNORECASE,
)
_NOT_INTERESTED = re.compile(
    r"\bnot interested\b|\bno thanks?\b|\bno,? thank you\b|\bnot a (good )?fit\b|\bnot (looking|in the market)\b|\bwe('| a)re (all set|good)\b|\bpass on this\b|\bnot (right now|at this time)\b|\bno need\b|\bnot relevant\b|\bwrong person\b",
    re.IGNORECASE,
)
_INTERESTED = re.compile(
    r"\binterested\b|\bsounds (good|great|interesting)\b|\btell me more\b|\bmore (info|information|details)\b|\blet'?s (talk|chat|connect|hop on|schedule|set up)\b|\bbook (a|the) (call|meeting|time)\b|\bsend (me )?(over )?(the |some )?(pricing|info|information|details|a proposal|more)\b|\bhow much\b|\bwhat('s| is) the (price|cost|pricing)\b|\b(free|available) (to talk|for a call|this week|next week)\b|\bschedule (a|the) (call|demo|meeting)\b|\byes\b",
    re.IGNORECASE,
)
_LABEL_TO_CATEGORY = {1: "interested", 2: "interested", 3: "interested", 4: "interested", -1: "not_interested", 0: "out_of_office"}


@dataclass(frozen=True)
class Classification:
    category: str
    rule: str  # the rule that decided it, so a person can see why


def strip_quoted(text: str) -> str:
    kept: list[str] = []
    for line in text.splitlines():
        if line.lstrip().startswith(">"):
            continue
        if _QUOTE_START.match(line):
            break
        kept.append(line)
    return "\n".join(kept).strip()


def classify(*, subject: str, body: str, sender: str = "", is_auto_reply: bool = False, instantly_label: int | None = None) -> Classification:
    text = strip_quoted(body)
    if _BOUNCE_SENDER.match(sender.strip()) or _BOUNCE_SUBJECT.search(subject):
        return Classification("bounce", "sender or subject is a delivery failure")
    if _UNSUBSCRIBE.search(text) or _UNSUBSCRIBE.search(subject):
        return Classification("unsubscribe", "asks to stop")
    if is_auto_reply or _OUT_OF_OFFICE.search(text) or _OUT_OF_OFFICE.search(subject):
        return Classification("out_of_office", "automatic reply or away message")
    if _NOT_INTERESTED.search(text):
        return Classification("not_interested", "a refusal")
    if _INTERESTED.search(text):
        return Classification("interested", "a yes or a question that buys time")
    if instantly_label in _LABEL_TO_CATEGORY:
        return Classification(_LABEL_TO_CATEGORY[instantly_label], "the Instantly label")
    return Classification("review", "no rule matched")
