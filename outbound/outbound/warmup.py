"""A warmup ramp as a pure function.

A new sending inbox starts small and grows by a fixed step each day until it reaches a cap, and the cap never goes above a stated daily
limit per inbox. The default shape (5, 10, 15, 20 ... up to the cap) is a common practice, not a vendor rule: no vendor page read for
this package prints a ramp, and the one warmup page that was read (ZeroBounce, 2026-12-13) gives a volume rule of about 0.1 percent of
a typical daily send. Treat the output as a planning aid and set the numbers to what the sending platform allows.
"""

from __future__ import annotations

DEFAULT_START = 5
DEFAULT_STEP = 5
DEFAULT_CAP = 40
DEFAULT_DAILY_LIMIT = 50


def warmup_schedule(days: int, *, start: int = DEFAULT_START, step: int = DEFAULT_STEP, cap: int = DEFAULT_CAP, daily_limit: int = DEFAULT_DAILY_LIMIT) -> list[int]:
    """Emails per inbox for each of `days` days. The value for a day is start + step * (day index), held at min(cap, daily_limit)."""
    if days < 1:
        raise ValueError("days must be at least 1")
    if start < 1 or step < 0 or cap < 1 or daily_limit < 1:
        raise ValueError("start, cap and daily_limit must be at least 1 and step at least 0")
    if start > daily_limit:
        raise ValueError(f"the first day ({start}) is already over the daily limit ({daily_limit})")
    ceiling = min(cap, daily_limit)
    return [min(start + step * day, ceiling) for day in range(days)]


def days_to_cap(*, start: int = DEFAULT_START, step: int = DEFAULT_STEP, cap: int = DEFAULT_CAP, daily_limit: int = DEFAULT_DAILY_LIMIT) -> int | None:
    """The first day number (1 based) at which the ramp reaches its ceiling, or None when a zero step never gets there."""
    ceiling = min(cap, daily_limit)
    if start >= ceiling:
        return 1
    if step == 0:
        return None
    return -(-(ceiling - start) // step) + 1


def total_capacity(inboxes: int, schedule: list[int]) -> list[int]:
    """Emails the whole set of inboxes can send each day."""
    if inboxes < 1:
        raise ValueError("inboxes must be at least 1")
    return [inboxes * n for n in schedule]
