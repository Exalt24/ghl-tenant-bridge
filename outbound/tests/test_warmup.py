from __future__ import annotations

import random

import pytest

from outbound import warmup as w


def test_the_default_ramp_is_5_10_15_20_and_holds_at_the_cap():
    assert w.warmup_schedule(10) == [5, 10, 15, 20, 25, 30, 35, 40, 40, 40]


def test_the_ramp_never_goes_above_the_stated_daily_limit_even_when_the_cap_is_higher():
    assert max(w.warmup_schedule(30, cap=100, daily_limit=30)) == 30
    assert w.warmup_schedule(4, start=5, step=5, cap=100, daily_limit=12) == [5, 10, 12, 12]


def test_a_start_over_the_limit_is_refused_not_clamped():
    with pytest.raises(ValueError, match="over the daily limit"):
        w.warmup_schedule(5, start=60, daily_limit=50)


@pytest.mark.parametrize("bad", [dict(days=0), dict(days=3, start=0), dict(days=3, step=-1), dict(days=3, cap=0), dict(days=3, daily_limit=0)])
def test_nonsense_numbers_are_refused(bad):
    with pytest.raises(ValueError):
        w.warmup_schedule(**bad)


def test_days_to_cap_and_total_capacity():
    assert w.days_to_cap() == 8 and w.days_to_cap(start=40) == 1 and w.days_to_cap(step=0) is None
    assert w.days_to_cap(start=5, step=10, cap=40) == 5
    assert w.total_capacity(3, [5, 10]) == [15, 30]
    with pytest.raises(ValueError):
        w.total_capacity(0, [5])


@pytest.mark.parametrize("seed", range(100))
def test_property_the_ramp_is_non_decreasing_bounded_and_matches_days_to_cap(seed):
    rng = random.Random(seed)
    limit = rng.randint(1, 200)
    kw = dict(start=rng.randint(1, limit), step=rng.randint(0, 20), cap=rng.randint(1, 300), daily_limit=limit)
    days = rng.randint(1, 60)
    out = w.warmup_schedule(days, **kw)
    assert len(out) == days and out == sorted(out)
    assert max(out) <= min(kw["cap"], limit), "a day went above the cap or the daily limit"
    assert out[0] == min(kw["start"], kw["cap"], limit)
    reach = w.days_to_cap(**kw)
    ceiling = min(kw["cap"], limit)
    if reach is not None and reach <= days:
        assert out[reach - 1] == ceiling and (reach == 1 or out[reach - 2] < ceiling)
    elif reach is None:
        assert max(out) < ceiling or kw["start"] >= ceiling
