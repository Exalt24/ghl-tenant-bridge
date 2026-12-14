"""Command line: `python -m outbound <command>`.

    clean       list hygiene over a CSV, with a report of what was dropped and why
    enrich      add person and company details to a cleaned list through Hunter, and split it into segments
    verify      run a short list through MillionVerifier, NeverBounce or ZeroBounce and write the verdicts
    upload      add a CSV to an Instantly campaign or list, in batches
    dns-check   SPF, DKIM, DMARC and MX checks for a sending domain
    warmup      a warmup ramp and the capacity it gives
    report      the weekly report (text and CSV) from Instantly analytics, live or from a saved answer
    triage      classify replies and route them: interested to HighLevel, unsubscribes to the suppression list

Exit codes: 0 done, 1 a check found a problem, 2 a configuration or usage error.
"""

from __future__ import annotations

import argparse
import csv
import json
import logging
import os
import sys
from datetime import date, timedelta
from pathlib import Path
from . import dns_check, enrich, hygiene, redact, report, warmup
from .config import Config, load_config
from .highlevel import HighLevel, Ledger, route_replies
from .http import ConfigError, VendorError
from .instantly import Instantly, parse_campaign_stats, parse_reply, total_uploaded
from .suppression import Suppression
from .verify import make_verifier, verify_many


def _live() -> bool:
    return os.environ.get("OUTBOUND_LIVE") == "1"


def _config(args: argparse.Namespace) -> Config:
    return load_config(args.config) if getattr(args, "config", None) else Config()


def cmd_clean(args: argparse.Namespace) -> int:
    cfg = _config(args)
    hcfg = cfg.hygiene
    if args.email_column:
        hcfg = hygiene.HygieneConfig(**{**hcfg.__dict__, "email_column": args.email_column})
    sup_path = args.suppression or (cfg.suppression_path if Path(cfg.suppression_path).exists() else None)
    sup = Suppression.load(sup_path, strip_plus=hcfg.strip_plus) if sup_path else Suppression(strip_plus=hcfg.strip_plus)
    rows, names = hygiene.read_csv(args.input)
    result = hygiene.clean_rows(rows, names, hcfg, sup)
    hygiene.write_csv(args.output, result.kept, names)
    if args.dropped:
        hygiene.write_dropped_csv(args.dropped, result.dropped)
    if args.report_csv:
        Path(args.report_csv).write_text(hygiene.report_to_csv(result), encoding="utf-8", newline="")
    print(hygiene.format_report(result))
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    cfg = _config(args)
    v = cfg.verifier
    verifier = make_verifier(v["vendor"], v["api_key_env"], base_url=v.get("base_url"), live=_live())
    rows, names = hygiene.read_csv(args.input)
    column = hygiene.find_email_column(names, args.email_column)
    outcome = verify_many(verifier, [r[column] for r in rows], single_call_cap=v["single_call_cap"] if "single_call_cap" in v else 200)
    by_email = {d.email: d for d in outcome.verdicts}
    with open(args.output, "w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh, lineterminator="\n")
        writer.writerow(names + ["verdict", "vendor_result", "vendor_sub"])
        for r in rows:
            d = by_email.get(r[column])
            writer.writerow([r[n] for n in names] + ([d.verdict, d.vendor_result, d.vendor_sub or ""] if d else ["error", "", ""]))
    for verdict, n in outcome.counts().items():
        print(f"{verdict:<9}{n:>6}")
    print(f"errors   {len(outcome.errors):>6}")
    return 0


def cmd_enrich(args: argparse.Namespace) -> int:
    cfg = _config(args)
    e = cfg.enrichment
    if not e:
        raise ConfigError("the config has no enrichment section")
    client = enrich.Hunter.from_env(e["api_key_env"], base_url=e.get("base_url") or enrich.BASE_URL, live=_live())
    rows, names = hygiene.read_csv(args.input)
    column = hygiene.find_email_column(names, args.email_column)
    sup_path = args.suppression or cfg.suppression_path
    sup = Suppression.load(sup_path, strip_plus=cfg.hygiene.strip_plus)
    try:
        result = enrich.enrich_rows(client, rows, column, sup, run_cap=e["run_cap"])
    finally:
        sup.save(sup_path)
    out_names = names + [c for c in enrich.ADDED_COLUMNS if c not in names]
    hygiene.write_csv(args.output, result.rows, out_names)
    for status, n in result.counts().items():
        print(f"{status:<12}{n:>6}")
    print(f"removed at the person's request {len(result.removed)} (added to the suppression list)")
    if args.segment_by:
        groups = enrich.segment_rows(result.rows, args.segment_by)
        for path, n in enrich.write_segments(args.segment_dir, Path(args.output).stem, groups, out_names):
            print(f"segment {path.name}: {n} rows")
    return 1 if result.errors else 0

def cmd_upload(args: argparse.Namespace) -> int:
    cfg = _config(args)
    client = Instantly.from_env(cfg.instantly["api_key_env"], base_url=cfg.instantly.get("base_url") or "https://api.instantly.ai/api/v2", live=_live())
    rows, _ = hygiene.read_csv(args.input)
    list_id = args.list_id
    if args.new_list:
        list_id = client.create_lead_list(args.new_list)["id"]
        print(f"created list {list_id}")
    results = client.add_leads(rows, campaign_id=args.campaign_id, list_id=list_id, batch_size=args.batch_size, key_prefix=args.key_prefix)
    for r in results:
        note = f" error={r.error}" if r.error else ""
        print(f"batch {r.index}: sent {r.sent} uploaded {r.uploaded} duplicates {r.duplicated + r.duplicate_email} blocklist {r.in_blocklist} invalid {r.invalid_email} skipped {r.skipped}{note}")
    print(f"uploaded {total_uploaded(results)} of {len(rows)}")
    return 1 if any(r.error for r in results) else 0


def cmd_dns_check(args: argparse.Namespace) -> int:
    if args.records:
        query = dns_check.dict_query(json.loads(Path(args.records).read_text(encoding="utf-8")))
    elif args.server:
        query = dns_check.server_query(args.server)
    else:
        raise ConfigError("give --records <zone.json> or --server <host:port>")
    selectors = tuple(s.strip() for s in args.selectors.split(",") if s.strip()) if args.selectors else dns_check.DEFAULT_DKIM_SELECTORS
    findings = dns_check.check_domain(args.domain, query, dkim_selectors=selectors)
    for f in findings:
        print(f"{f.severity.upper():<5} {f.code}: {f.message}")
    fails = sum(1 for f in findings if f.severity == "fail")
    print(f"{args.domain}: {fails} failure(s), {len(findings) - fails} warning(s)")
    return 1 if fails else 0


def cmd_warmup(args: argparse.Namespace) -> int:
    schedule = warmup.warmup_schedule(args.days, start=args.start, step=args.step, cap=args.cap, daily_limit=args.limit)
    capacity = warmup.total_capacity(args.inboxes, schedule)
    print(f"{'day':>4}{'per inbox':>11}{'all inboxes':>13}")
    for day, (one, total) in enumerate(zip(schedule, capacity), 1):
        print(f"{day:>4}{one:>11}{total:>13}")
    reach = warmup.days_to_cap(start=args.start, step=args.step, cap=args.cap, daily_limit=args.limit)
    print(f"ceiling {min(args.cap, args.limit)} a day per inbox, reached on day {reach if reach else 'never (step is 0)'}")
    return 0


def cmd_report(args: argparse.Namespace) -> int:
    cfg = _config(args)
    end = date.fromisoformat(args.end) if args.end else date.today()
    start = date.fromisoformat(args.start) if args.start else end - timedelta(days=7)
    if args.analytics:
        raw = json.loads(Path(args.analytics).read_text(encoding="utf-8"))
        stats = [parse_campaign_stats(row) for row in raw]
    else:
        client = Instantly.from_env(cfg.instantly["api_key_env"], base_url=cfg.instantly.get("base_url") or "https://api.instantly.ai/api/v2", live=_live())
        stats = client.campaign_analytics(start_date=start.isoformat(), end_date=end.isoformat())
    pct = args.threshold if args.threshold is not None else cfg.bounce_alert_pct
    rep = report.build_report(stats, period=f"{start.isoformat()} to {end.isoformat()}", bounce_alert_pct=pct)
    text = report.render_text(rep)
    print(text, end="")
    if args.text_out:
        Path(args.text_out).write_text(text, encoding="utf-8", newline="")
    if args.csv_out:
        Path(args.csv_out).write_text(report.render_csv(rep), encoding="utf-8", newline="")
    return 1 if rep.alerts else 0


def cmd_triage(args: argparse.Namespace) -> int:
    cfg = _config(args)
    if args.replies:
        replies = [parse_reply(r) for r in json.loads(Path(args.replies).read_text(encoding="utf-8"))["items"]]
    else:
        client = Instantly.from_env(cfg.instantly["api_key_env"], base_url=cfg.instantly.get("base_url") or "https://api.instantly.ai/api/v2", live=_live())
        replies = client.list_replies(campaign_id=args.campaign_id, since=args.since)
    sup_path = args.suppression or cfg.suppression_path
    sup = Suppression.load(sup_path, strip_plus=cfg.hygiene.strip_plus)
    ledger = Ledger(args.ledger or cfg.ledger_path)
    h = cfg.highlevel
    hl = None
    if h and not args.no_highlevel:
        hl = HighLevel.from_env(
            token_env=h["token_env"], location_env=h["location_id_env"], pipeline_env=h["pipeline_id_env"], stage_env=h.get("stage_id_env"), base_url=h.get("base_url") or "https://services.leadconnectorhq.com", live=_live()
        )
    try:
        s = route_replies(replies, ledger=ledger, suppression=sup, highlevel=hl)
    finally:
        sup.save(sup_path)
        ledger.close()
    print(f"replies {s.seen}: " + ", ".join(f"{k} {v}" for k, v in sorted(s.by_category.items())))
    print(f"contacts created {s.contacts_created}, matched {s.contacts_matched}; opportunities created {s.opportunities_created}, existing {s.opportunities_existing}")
    print(f"suppressed {s.suppressed}, already done {s.already_done}, resumed {s.resumed}, failed {s.failed}")
    return 1 if s.failed else 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="outbound", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--config", help="JSON config with the names of the environment variables that hold each key")
    sub = p.add_subparsers(dest="command", required=True)

    c = sub.add_parser("clean", help="list hygiene over a CSV")
    c.add_argument("input")
    c.add_argument("output")
    c.add_argument("--dropped", help="CSV of every dropped row with its reason")
    c.add_argument("--report-csv", help="CSV of the counts")
    c.add_argument("--suppression", help="suppression list file (addresses and @domains, one per line)")
    c.add_argument("--email-column")
    c.set_defaults(func=cmd_clean)

    v = sub.add_parser("verify", help="verify a short CSV through the vendor named in the config")
    v.add_argument("input")
    v.add_argument("output")
    v.add_argument("--email-column")
    v.set_defaults(func=cmd_verify)

    n = sub.add_parser("enrich", help="add person and company details through Hunter, optionally split into segments")
    n.add_argument("input")
    n.add_argument("output")
    n.add_argument("--email-column")
    n.add_argument("--suppression", help="suppression list file; an address whose owner asked Hunter to stop processing it is added here")
    n.add_argument("--segment-by", help="a column to split the enriched list by, for example seniority, industry or employees")
    n.add_argument("--segment-dir", default="segments", help="where the segment files go")
    n.set_defaults(func=cmd_enrich)

    u = sub.add_parser("upload", help="add a CSV to an Instantly campaign or list")
    u.add_argument("input")
    target = u.add_mutually_exclusive_group(required=True)
    target.add_argument("--campaign-id")
    target.add_argument("--list-id")
    target.add_argument("--new-list", help="create a lead list with this name and add to it")
    u.add_argument("--batch-size", type=int, default=500)
    u.add_argument("--key-prefix", default="outbound")
    u.set_defaults(func=cmd_upload)

    d = sub.add_parser("dns-check", help="SPF, DKIM, DMARC and MX for a sending domain")
    d.add_argument("domain")
    d.add_argument("--records", help="a saved zone: JSON of {\"name|TYPE\": [values]}")
    d.add_argument("--server", help="a name server host:port (needs dnspython)")
    d.add_argument("--selectors", help="comma separated DKIM selectors to try")
    d.set_defaults(func=cmd_dns_check)

    w = sub.add_parser("warmup", help="a warmup ramp")
    w.add_argument("--days", type=int, default=21)
    w.add_argument("--start", type=int, default=warmup.DEFAULT_START)
    w.add_argument("--step", type=int, default=warmup.DEFAULT_STEP)
    w.add_argument("--cap", type=int, default=warmup.DEFAULT_CAP)
    w.add_argument("--limit", type=int, default=warmup.DEFAULT_DAILY_LIMIT, help="the stated daily limit per inbox; the ramp never goes above it")
    w.add_argument("--inboxes", type=int, default=1)
    w.set_defaults(func=cmd_warmup)

    r = sub.add_parser("report", help="the weekly report")
    r.add_argument("--analytics", help="a saved campaign analytics answer (JSON list) instead of a live call")
    r.add_argument("--start")
    r.add_argument("--end")
    r.add_argument("--threshold", type=float, help="bounce alert threshold in percent (default 2)")
    r.add_argument("--text-out")
    r.add_argument("--csv-out")
    r.set_defaults(func=cmd_report)

    t = sub.add_parser("triage", help="classify replies and route them")
    t.add_argument("--replies", help="a saved emails answer ({\"items\": [...]}) instead of a live call")
    t.add_argument("--campaign-id")
    t.add_argument("--since")
    t.add_argument("--suppression")
    t.add_argument("--ledger")
    t.add_argument("--no-highlevel", action="store_true")
    t.set_defaults(func=cmd_triage)
    return p


def main(argv: list[str] | None = None) -> int:
    redact.install()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s", stream=sys.stderr)
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except (ConfigError, ValueError, KeyError, FileNotFoundError) as exc:
        print(f"error: {redact.mask(str(exc))}", file=sys.stderr)
        return 2
    except VendorError as exc:
        print(f"error: {redact.mask(str(exc))}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
