"""Write the morning page and the workbook.

    python report.py --sample                          a made-up solar company
    GHL_PIT=... python report.py --location <id> --config config.json   a real sub-account, read only

The page is one HTML file for the 8:30 meeting. The workbook holds the same numbers and every
list behind them, for Excel or Google Sheets.
"""
import argparse
import html
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import metrics

COLUMNS = [("salesperson", "Salesperson"), ("new_leads", "New leads"), ("contacted", "Contacted"),
           ("outstanding", "Outstanding"), ("calls", "Calls"), ("follow_ups", "Follow-ups"),
           ("overdue", "Overdue"), ("quotes_sent", "Quotes sent"), ("won", "Sales won"),
           ("conversion_percent", "Conversion %"), ("kw_month", "Solar kW"), ("kwh_month", "Battery kWh"),
           ("target_percent", "Target %")]
MONTH_COLUMNS = [("salesperson", "Salesperson"), ("won_month", "Sales"), ("value_month", "Sales value"),
                 ("kw_month", "Solar kW"), ("kwh_month", "Battery kWh"), ("extras_month", "Extra products"),
                 ("target", "Target"), ("target_percent", "Target %"), ("commission", "Commission")]
LISTS = [("uncontacted", "Leads not contacted", "Not contacted"),
         ("overdue", "Overdue follow-ups", "Overdue"),
         ("quotes_not_followed", "Quotes not followed up", "Quotes waiting"),
         ("unassigned", "Leads with no salesperson", "Unassigned"),
         ("stale", "Open deals gone quiet", "Gone quiet"),
         ("lost", "Lost this month and why", "Lost reasons"),
         ("duplicates", "Duplicate contacts", "Duplicates"),
         ("incomplete", "Incomplete records", "Incomplete"),
         ("reactivate", "Older leads to reactivate", "Reactivate")]
RED_WHEN_ABOVE_ZERO = {"outstanding", "overdue"}
STYLE = """
body{font:15px/1.45 system-ui,Segoe UI,Arial,sans-serif;margin:0;background:#f5f6f4;color:#17201c}
main{max-width:1180px;margin:0 auto;padding:24px}
h1{font-size:24px;margin:0}h2{font-size:17px;margin:28px 0 8px}
.sub{color:#59635e;margin:2px 0 16px}
.problems{background:#fff4e5;border-left:5px solid #c77700;padding:10px 18px 10px 38px}
.problems li{margin:5px 0;font-size:16px}
.wrap{overflow-x:auto}table{border-collapse:collapse;width:100%;background:#fff}
th,td{border-bottom:1px solid #e1e5e2;padding:7px 7px;text-align:right;white-space:nowrap}
th{font-size:11px;text-transform:uppercase;color:#59635e;white-space:normal;vertical-align:bottom}
th:first-child,td:first-child{text-align:left}
td.bad{background:#fde8e6;font-weight:700}
details{background:#fff;margin:8px 0;padding:8px 14px}summary{cursor:pointer;font-weight:600}
"""


def show(value):
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    text = f"{value:,.2f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


def table(columns, rows):
    head = "".join(f"<th>{html.escape(label)}</th>" for _, label in columns)
    body = []
    for row in rows:
        cells = []
        for key, _ in columns:
            bad = key in RED_WHEN_ABOVE_ZERO and row.get(key)
            cells.append(f'<td{" class=bad" if bad else ""}>{html.escape(show(row.get(key)))}</td>')
        body.append("<tr>" + "".join(cells) + "</tr>")
    return f'<div class="wrap"><table><tr>{head}</tr>{"".join(body)}</table></div>'


def keys_of(rows):
    return [(k, k.replace("_", " ").capitalize()) for k in rows[0]]


def render_html(report, week, company, note):
    when = report["report_time"]
    title = f"{company}: sales morning report"
    out = [f"<!doctype html><html lang=en><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>",
           f"<title>{html.escape(title)}</title><style>{STYLE}</style><main>",
           f"<h1>{html.escape(title)}</h1>",
           f"<p class=sub>{when:%A %d %B %Y, %H:%M} {when.tzname() or ''}. Activity since {report['activity_from']:%A %d %B}; "
           f"solar, battery, conversion and target are month to date. {html.escape(note)}</p>",
           "<h2>What needs attention today</h2><ul class=problems>"]
    out += [f"<li>{html.escape(p)}</li>" for p in report["problems"]] or ["<li>Nothing is waiting.</li>"]
    out += ["</ul><h2>By salesperson</h2>", table(COLUMNS, report["people"]),
            "<h2>Last five business days against the five before</h2>",
            table([("measure", "Measure"), ("this", "Last five days"), ("previous", "Five before")],
                  [dict(measure=k, **v) for k, v in week.items()]),
            "<h2>Month to date: sales and commission</h2>", table(MONTH_COLUMNS, report["people"]),
            "<h2>The names behind the numbers</h2>"]
    for key, label, _ in LISTS:
        rows = report["lists"][key]
        out.append(f"<details><summary>{html.escape(label)} ({len(rows)})</summary>"
                   + (table(keys_of(rows), rows) if rows else "<p>None.</p>") + "</details>")
    out.append("</main></html>")
    return "".join(out)


def write_workbook(report, week, path):
    from openpyxl import Workbook
    from openpyxl.styles import Font
    from openpyxl.utils import get_column_letter

    def sheet(book, name, columns, rows):
        ws = book.create_sheet(name)
        ws.append([label for _, label in columns])
        for row in rows:
            values = [row.get(key) for key, _ in columns]
            ws.append([float(v) if v.__class__.__name__ == "Decimal" else v for v in values])
            for cell in ws[ws.max_row]:
                # a lead called "=HYPERLINK(...)" must stay text when the file is opened
                if isinstance(cell.value, str) and cell.value[:1] in ("=", "+", "-", "@"):
                    cell.data_type = "s"
                    cell.quotePrefix = True
        for i, (_, label) in enumerate(columns, 1):
            ws.column_dimensions[get_column_letter(i)].width = max(14, len(label) + 4)
            ws.cell(1, i).font = Font(bold=True)
        ws.freeze_panes = "B2"

    book = Workbook()
    book.remove(book.active)
    sheet(book, "Daily by salesperson", COLUMNS, report["people"])
    sheet(book, "Problems", [("problem", "Problem")], [{"problem": p} for p in report["problems"]])
    sheet(book, "Weekly", [("measure", "Measure"), ("this", "Last five days"), ("previous", "Five before")],
          [dict(measure=k, **v) for k, v in week.items()])
    sheet(book, "Month and commission", MONTH_COLUMNS, report["people"])
    for key, _, short in LISTS:
        rows = report["lists"][key]
        sheet(book, short, keys_of(rows) if rows else [("none", "Nothing to show")], rows)
    book.save(path)


def load_rules(path):
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    zone = timezone(timedelta(hours=raw.pop("utc_offset_hours")), raw.pop("time_zone_name", None) or "local")
    company = raw.pop("company", "Sales")
    raw["holidays"] = tuple(raw.get("holidays", ()))
    return metrics.Rules(**raw), zone, company


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--sample", action="store_true", help="made-up data, no account needed")
    parser.add_argument("--location", help="HighLevel sub-account id")
    parser.add_argument("--config", help="JSON file, see config.example.json")
    parser.add_argument("--out", default="out", help="folder for the two files")
    args = parser.parse_args(argv)

    if args.sample:
        import sample
        data, rules, now, company = sample.build(), sample.rules(), sample.SAMPLE_NOW, "Sample Solar Co"
        note = "Invented sample data."
    else:
        if not (args.location and args.config and os.environ.get("GHL_PIT")):
            parser.error("give --sample, or --location and --config with GHL_PIT in the environment")
        from ghl import Client
        rules, zone, company = load_rules(args.config)
        data = Client(os.environ["GHL_PIT"], args.location).pull()
        now, note = datetime.now(zone), "Read from HighLevel."

    report, week = metrics.build(data, rules, now), metrics.week(data, rules, now)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "morning-report.html").write_text(render_html(report, week, company, note), encoding="utf-8")
    write_workbook(report, week, out / "sales-report.xlsx")
    print(f"{len(data['contacts'])} contacts, {len(data['opportunities'])} opportunities, "
          f"{len(data['users'])} salespeople -> {out / 'morning-report.html'}, {out / 'sales-report.xlsx'}")
    for problem in report["problems"]:
        print("  " + problem)
    return 0


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).parent))
    sys.exit(main())
