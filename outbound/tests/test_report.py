from __future__ import annotations

import csv
import io
import json
import random
from pathlib import Path

import pytest

from outbound import report as r
from outbound.instantly import CampaignStats, parse_campaign_stats

CONTRACTS = Path(__file__).resolve().parent.parent / "contracts" / "instantly"


def stats(name="c", contacted=1000, sent=3000, bounced=10, replies=40, opps=5, status=1, cid=None):
    return CampaignStats(cid or name, name, status, contacted, contacted, sent, replies, replies, bounced, 0, opps)


def test_positive_control_the_documented_example_gives_the_arithmetic_by_hand():
    row = json.loads((CONTRACTS / "campaigns_analytics.doc.json").read_text(encoding="utf-8"))[0]
    rep = r.build_report([parse_campaign_stats(row)], period="week")
    (line,) = rep.rows
    assert (line.contacted, line.sent, line.bounced, line.replies, line.booked) == (1200, 5000, 50, 280, 10)
    assert round(line.bounce_rate, 4) == round(50 / 1200 * 100, 4) == 4.1667 and round(line.reply_rate, 4) == 23.3333
    assert any(a.startswith("BOUNCE ALERT My Test Campaign: 4.2%") for a in rep.alerts)


def test_the_alert_fires_above_two_percent_and_not_at_or_below_it():
    assert r.build_report([stats(contacted=1000, bounced=20)], period="p").alerts == []  # exactly 2.0 percent
    assert r.build_report([stats(contacted=1000, bounced=21)], period="p").alerts != []
    assert r.build_report([stats(contacted=1000, bounced=0)], period="p").alerts == []


def test_the_threshold_is_configurable_and_bounded():
    assert r.build_report([stats(contacted=1000, bounced=30)], period="p", bounce_alert_pct=5.0).alerts == []
    assert r.build_report([stats(contacted=1000, bounced=30)], period="p", bounce_alert_pct=1.0).alerts != []
    for bad in (0, -1, 101):
        with pytest.raises(ValueError):
            r.build_report([], period="p", bounce_alert_pct=bad)


def test_nothing_contacted_is_n_a_never_zero_and_never_an_alert():
    rep = r.build_report([stats(contacted=0, sent=0, bounced=0, replies=0)], period="p")
    assert rep.rows[0].bounce_rate is None and rep.alerts == []
    assert "n/a" in r.render_text(rep)
    assert r.render_csv(rep).splitlines()[1] == "c,Active,0,0,0,,0,,5"


def test_an_unhealthy_status_is_its_own_alert_even_with_a_clean_bounce_rate():
    rep = r.build_report([stats(name="a", status=-2), stats(name="b", status=-99), stats(name="c", status=-1), stats(name="d", status=2)], period="p")
    assert [a.split(":")[0] for a in rep.alerts] == ["STATUS ALERT a", "STATUS ALERT b", "STATUS ALERT c"]
    assert rep.alerts[0].endswith("Bounce Protect") and rep.alerts[1].endswith("Account Suspended")


def test_the_total_row_sums_and_raises_its_own_alert_across_campaigns():
    rep = r.build_report([stats(name="a", contacted=1000, bounced=19), stats(name="b", contacted=1000, bounced=19)], period="p")
    assert rep.totals.contacted == 2000 and rep.totals.bounced == 38 and rep.alerts == []
    rep = r.build_report([stats(name="a", contacted=1000, bounced=30), stats(name="b", contacted=1000, bounced=30)], period="p")
    assert sum("all campaigns" in a for a in rep.alerts) == 1 and len(rep.alerts) == 3


def test_text_and_csv_carry_the_same_numbers():
    rep = r.build_report([stats(name="Alpha", contacted=800, sent=2000, bounced=8, replies=40, opps=4), stats(name="Beta", contacted=200, sent=500, bounced=10, replies=2, opps=0)], period="2026-12-01 to 2026-12-07")
    text = r.render_text(rep)
    assert text.startswith("Weekly cold email report, 2026-12-01 to 2026-12-07") and "BOUNCE ALERT Beta: 5.0%" in text
    assert "Booked leads are the opportunities" in text
    rows = list(csv.DictReader(io.StringIO(r.render_csv(rep))))
    assert [x["campaign"] for x in rows] == ["Alpha", "Beta", "TOTAL"]
    assert rows[0]["bounce_rate_pct"] == "1.00" and rows[0]["reply_rate_pct"] == "5.00" and rows[0]["booked_leads"] == "4"
    assert rows[2]["contacted"] == "1000" and rows[2]["bounce_rate_pct"] == "1.80"


def test_the_text_report_fits_one_page_for_a_big_workspace_and_the_csv_has_every_row():
    many = [stats(name=f"c{i:03d}", sent=1000 - i) for i in range(70)]
    rep = r.build_report(many, period="p")
    assert len(r.render_text(rep).splitlines()) < 62 and "and 30 more campaigns in the CSV" in r.render_text(rep)
    assert len(r.render_csv(rep).splitlines()) == 72


@pytest.mark.parametrize("seed", range(60))
def test_property_an_alert_exists_for_a_campaign_exactly_when_its_rate_is_over_the_threshold(seed):
    rng = random.Random(seed)
    threshold = rng.choice([0.5, 1.0, 2.0, 3.5, 10.0])
    data = [stats(name=f"c{i}", contacted=rng.randint(0, 2000), bounced=rng.randint(0, 100), sent=rng.randint(0, 9000), status=rng.choice([0, 1, 2, 3])) for i in range(rng.randint(1, 8))]
    rep = r.build_report(data, period="p", bounce_alert_pct=threshold)
    for s in data:
        over = s.contacted > 0 and s.bounced / s.contacted * 100 > threshold
        assert over == any(a.startswith(f"BOUNCE ALERT {s.name}:") for a in rep.alerts), (s, threshold)
    assert rep.totals.contacted == sum(s.contacted for s in data) and rep.totals.sent == sum(s.sent for s in data)
