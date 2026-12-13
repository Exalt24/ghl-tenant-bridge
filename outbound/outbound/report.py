"""The weekly report: sends, bounce rate, reply rate and booked leads per campaign, with an alert line when a bounce rate is too high.

Definitions (also in docs/cold-email-ops.md), all from the fields of the Instantly campaign analytics answer:
    sends          emails_sent_count
    contacted      contacted_count, leads whose sequence has started
    bounce rate    bounced_count / contacted_count     (both count leads, so a lead that bounced is not divided by emails)
    reply rate     reply_count_unique / contacted_count (first reply per lead, automatic replies left out by the vendor)
    booked leads   total_opportunities, the unique opportunities created; the answer has no field called "booked", so this is a proxy
A rate with nothing contacted is shown as n/a, never as zero.

The alert threshold is 2 percent by default. Reason: the one vendor page read for this report that states a figure (ZeroBounce, status codes, valid
addresses "will have a very low bounce rate of under 2%") treats under 2 percent as the healthy range for verified addresses, so a campaign
above it is sending to a list that was not cleaned, or from a domain that needs a look. It is a setting, not a rule from Instantly.
"""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass, field

from .instantly import CAMPAIGN_STATUS, CampaignStats

DEFAULT_BOUNCE_ALERT_PCT = 2.0
UNHEALTHY_STATUSES = {-99, -1, -2}
MAX_TEXT_ROWS = 40


@dataclass(frozen=True)
class Row:
    name: str
    status: str
    contacted: int
    sent: int
    bounced: int
    replies: int
    booked: int
    bounce_rate: float | None
    reply_rate: float | None


@dataclass
class Report:
    period: str
    rows: list[Row]
    totals: Row
    alerts: list[str] = field(default_factory=list)
    threshold_pct: float = DEFAULT_BOUNCE_ALERT_PCT


def rate(part: int, whole: int) -> float | None:
    return None if whole <= 0 else part / whole * 100.0


def _row(name: str, status: str, contacted: int, sent: int, bounced: int, replies: int, booked: int) -> Row:
    return Row(name, status, contacted, sent, bounced, replies, booked, rate(bounced, contacted), rate(replies, contacted))


def build_report(stats: list[CampaignStats], *, period: str, bounce_alert_pct: float = DEFAULT_BOUNCE_ALERT_PCT) -> Report:
    if not 0 < bounce_alert_pct <= 100:
        raise ValueError("bounce_alert_pct must be above 0 and at most 100")
    ordered = sorted(stats, key=lambda s: (-s.sent, s.name))
    rows = [_row(s.name or s.campaign_id, CAMPAIGN_STATUS.get(s.status, f"status {s.status}"), s.contacted, s.sent, s.bounced, s.replies_unique, s.opportunities) for s in ordered]
    totals = _row("TOTAL", "", sum(s.contacted for s in stats), sum(s.sent for s in stats), sum(s.bounced for s in stats), sum(s.replies_unique for s in stats), sum(s.opportunities for s in stats))
    alerts: list[str] = []
    for s, row in zip(ordered, rows):
        if row.bounce_rate is not None and row.bounce_rate > bounce_alert_pct:
            alerts.append(f"BOUNCE ALERT {row.name}: {row.bounce_rate:.1f}% over the {bounce_alert_pct:.1f}% threshold ({row.bounced} of {row.contacted} contacted)")
        if s.status in UNHEALTHY_STATUSES:
            alerts.append(f"STATUS ALERT {row.name}: Instantly reports {row.status}")
    if totals.bounce_rate is not None and totals.bounce_rate > bounce_alert_pct and len(rows) > 1:
        alerts.append(f"BOUNCE ALERT all campaigns: {totals.bounce_rate:.1f}% over the {bounce_alert_pct:.1f}% threshold ({totals.bounced} of {totals.contacted} contacted)")
    return Report(period=period, rows=rows, totals=totals, alerts=alerts, threshold_pct=bounce_alert_pct)


def _pct(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.1f}%"


def render_text(report: Report) -> str:
    lines = [f"Weekly cold email report, {report.period}", ""]
    if report.alerts:
        lines += report.alerts + [""]
    else:
        lines += [f"No alerts: every bounce rate is at or under {report.threshold_pct:.1f}%.", ""]
    head = f"{'campaign':<30}{'status':<12}{'contacted':>10}{'sent':>8}{'bounce':>8}{'reply':>8}{'booked':>8}"
    lines += [head, "-" * len(head)]
    for r in report.rows[:MAX_TEXT_ROWS]:
        lines.append(f"{r.name[:29]:<30}{r.status[:11]:<12}{r.contacted:>10}{r.sent:>8}{_pct(r.bounce_rate):>8}{_pct(r.reply_rate):>8}{r.booked:>8}")
    if len(report.rows) > MAX_TEXT_ROWS:
        lines.append(f"... and {len(report.rows) - MAX_TEXT_ROWS} more campaigns in the CSV")
    t = report.totals
    lines += ["-" * len(head), f"{'TOTAL':<30}{'':<12}{t.contacted:>10}{t.sent:>8}{_pct(t.bounce_rate):>8}{_pct(t.reply_rate):>8}{t.booked:>8}", ""]
    lines.append("Booked leads are the opportunities Instantly counted in the period. Rates are per contacted lead.")
    return "\n".join(lines) + "\n"


def render_csv(report: Report) -> str:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(["campaign", "status", "contacted", "sent", "bounced", "bounce_rate_pct", "replies_unique", "reply_rate_pct", "booked_leads"])
    for r in report.rows + [report.totals]:
        writer.writerow([r.name, r.status, r.contacted, r.sent, r.bounced, "" if r.bounce_rate is None else f"{r.bounce_rate:.2f}", r.replies, "" if r.reply_rate is None else f"{r.reply_rate:.2f}", r.booked])
    return out.getvalue()
