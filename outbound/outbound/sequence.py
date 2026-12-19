"""The email steps of a cold campaign, read once from a JSON file and shared by the Smartlead and Acquisity clients.

    {"steps": [{"delay_days": 0, "subject": "...", "body": "..."}, {"delay_days": 3, "subject": "...", "body": "..."}]}

A step with no subject or no body, a first step that waits, a negative wait and more than MAX_STEPS steps are refused before any request is made, so a typo in
the file never becomes a half saved sequence at the vendor.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

MAX_STEPS = 10
MAX_DELAY_DAYS = 90


@dataclass(frozen=True)
class Step:
    delay_days: int
    subject: str
    body: str


def parse_steps(raw: Any) -> list[Step]:
    items = raw.get("steps") if isinstance(raw, dict) else raw
    if not isinstance(items, list) or not items:
        raise ValueError("the sequence needs a non-empty list of steps")
    if len(items) > MAX_STEPS:
        raise ValueError(f"the sequence has {len(items)} steps and the limit here is {MAX_STEPS}")
    steps: list[Step] = []
    for number, item in enumerate(items, 1):
        if not isinstance(item, dict):
            raise ValueError(f"step {number} is not an object")
        delay = item.get("delay_days", 0)
        if isinstance(delay, bool) or not isinstance(delay, int) or not 0 <= delay <= MAX_DELAY_DAYS:
            raise ValueError(f"step {number}: delay_days must be a whole number from 0 to {MAX_DELAY_DAYS}")
        if number == 1 and delay != 0:
            raise ValueError("step 1: the first email goes out at once, so delay_days must be 0")
        subject, body = item.get("subject"), item.get("body")
        if not isinstance(subject, str) or not subject.strip():
            raise ValueError(f"step {number}: subject is empty")
        if not isinstance(body, str) or not body.strip():
            raise ValueError(f"step {number}: body is empty")
        steps.append(Step(delay, subject.strip(), body.strip()))
    return steps


def load_steps(path: str | Path) -> list[Step]:
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except ValueError:
        raise ValueError(f"sequence file is not valid JSON: {path}") from None
    return parse_steps(raw)
