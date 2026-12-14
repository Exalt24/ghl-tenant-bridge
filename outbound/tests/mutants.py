#!/usr/bin/env python3
# LIFESPAN: permanent
"""
Mutation check for the outbound package: each mutant breaks ONE guard in a temp copy of the package and the test suite, run
against that copy, must go red (pytest exit code 1, with the first failing test named). A mutant whose anchor is not found
exactly once is STALE and fails the run, so a reworded line cannot turn this into a quiet pass. The unmutated copy is run
first and must pass, so a red run is the mutant's doing.

Usage:  python tests/mutants.py [name filter ...]   (run from outbound/ or anywhere)
"""
import concurrent.futures
import os
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # outbound/
REPO = os.path.dirname(ROOT)
JOBS = 4

# (name, file under outbound/outbound/, anchor found exactly once, replacement)
MUTANTS = [
    # list hygiene: one mutant per reason, then the dedupe key and the suppression match
    ("role accounts are kept", "hygiene.py", "elif cfg.drop_roles and emails.is_role(address, cfg.role_accounts):", "elif False:"),
    ("disposable domains are kept", "hygiene.py", "elif emails.is_disposable(address, cfg.disposable_domains):", "elif False:"),
    ("suppressed rows are kept", "hygiene.py", "elif sup.matches(address) is not None:", "elif False:"),
    ("duplicates are kept", "hygiene.py", "if key in seen:", "if False:"),
    ("syntax is not checked", "hygiene.py", "elif emails.syntax_problem(address) is not None:", "elif False:"),
    ("the dedupe key is the bare address", "hygiene.py", "key = emails.dedupe_key(address, strip_plus=cfg.strip_plus, fold_gmail_dots=cfg.fold_gmail_dots)", "key = address"),
    ("dropped rows are not recorded", "hygiene.py", 'result.dropped.append(Dropped(number, address or str(row.get(column) or ""), reason))', "pass"),
    ("kept addresses are not normalised", "hygiene.py", "result.kept.append({**row, column: address})", "result.kept.append(dict(row))"),
    ("a role account with a plus tag is kept", "emails.py", "return local_base(local).lower() in roles", "return local.lower() in roles"),
    ("info is not a role account", "emails.py", '"hr", "info", "jobs"', '"hr", "jobs"'),
    ("a disposable subdomain is kept", "emails.py", 'return any(".".join(parts[i:]) in domains for i in range(len(parts) - 1))', "return domain in domains"),
    ("a local part of any length is accepted", "emails.py", "if len(local) > MAX_LOCAL_CHARS:", "if False:"),
    ("a domain label of any length is accepted", "emails.py", "if any(len(label) > MAX_LABEL_CHARS or not _LABEL.match(label) for label in labels):", "if any(not _LABEL.match(label) for label in labels):"),
    ("the plus tag is part of the dedupe key", "emails.py", 'return local.split("+", 1)[0] if strip_plus else local', "return local"),
    ("gmail dots fold without being asked", "emails.py", 'if fold_gmail_dots and domain in ("gmail.com", "googlemail.com"):', 'if domain in ("gmail.com", "googlemail.com"):'),
    ("a suppressed domain is not matched", "suppression.py", 'return "domain" if domain in self._domains else None', "return None"),
    ("suppression matches the exact spelling only", "suppression.py", "if emails.dedupe_key(address, strip_plus=self.strip_plus) in self._addresses:", "if address in self._addresses:"),
    ("the suppression list is written in place", "suppression.py", "os.replace(tmp, p)", 'p.write_text("".join(e + "\\n" for e in self.entries()), encoding="utf-8")'),
    # verification clients: the mapping, the key, the limits
    ("millionverifier catch_all reads as valid", "verify/millionverifier.py", '"catch_all": "risky",', '"catch_all": "valid",'),
    ("an unmapped word reads as valid", "verify/millionverifier.py", 'verdict=verdict or "unknown",', 'verdict=verdict or "valid",'),
    ("the millionverifier timeout is not range checked", "verify/millionverifier.py", "if not 2 <= timeout_s <= 60:", "if False:"),
    ("the millionverifier key is in repr", "verify/millionverifier.py", 'return f"MillionVerifier(base_url={self.base_url!r})"', 'return f"MillionVerifier({self._key})"'),
    ("neverbounce disposable reads as valid", "verify/neverbounce.py", '"disposable": "invalid",', '"disposable": "valid",'),
    ("a neverbounce throttle is not waited out", "verify/neverbounce.py", 'if exc.kind == "rate_limited" and attempt + 1 < self.max_tries:', "if False:"),
    ("zerobounce catch-all reads as valid", "verify/zerobounce.py", '"catch-all": "risky",', '"catch-all": "valid",'),
    ("a zerobounce role based accept all reads as valid", "verify/zerobounce.py", '("valid", "role_based_accept_all"): "risky",', '("valid", "role_based_accept_all"): "valid",'),
    ("a zerobounce disposable sub status reads as valid", "verify/zerobounce.py", '("do_not_mail", "disposable"): "invalid",', '("do_not_mail", "disposable"): "valid",'),
    ("the zerobounce block wait is one second", "verify/zerobounce.py", "BLOCK_SECONDS = 60.0", "BLOCK_SECONDS = 1.0"),
    ("a zerobounce credits error is read as a balance", "verify/zerobounce.py", "if value < 0:", "if False:"),
    ("a missing key variable falls back to its own name", "verify/base.py", 'value = (source.get(name) or "").strip()', 'value = (source.get(name) or name).strip()'),
    ("the key is not registered for log masking", "verify/base.py", "redact.register(value)", "pass"),
    ("a batch goes on after an auth failure", "verify/base.py", 'if exc.kind in ("auth", "credits"):', "if False:"),
    ("the single call cap is not enforced", "verify/base.py", "if len(addresses) > single_call_cap:", "if False:"),
    # the shared HTTP layer
    ("a 429 is not retried", "http.py", "if res.status == 429:", "if False:"),
    ("Retry-After is ignored", "http.py", "wait = retry_after_seconds(res.headers)", "wait = None"),
    ("a wait over the cap is slept", "http.py", "if seconds > self.max_wait_s:", "if False:"),
    ("a server error is not retried", "http.py", "if res.status >= 500:", "if False:"),
    ("the backoff never grows", "http.py", "return min(self.backoff_base_s * (2**attempt), self.max_wait_s)", "return min(self.backoff_base_s, self.max_wait_s)"),
    ("the url travels in a transport error", "http.py", 'raise VendorError("transport", self.vendor, exc.kind) from None', 'raise VendorError("transport", self.vendor, url) from None'),
    ("a far host needs no live switch", "http.py", "if not live:", "if False:"),
    ("a far host may use http", "http.py", 'if parsed.scheme != "https":', "if False:"),
    ("a plus in an address is sent raw", "http.py", 'quote_via=urllib.parse.quote, safe=""', 'quote_via=urllib.parse.quote, safe="+@"'),
    ("a bearer token is masked only when registered", "redact.py", "return _BEARER.sub(lambda m: m.group(1) + MASK, text)", "return text"),
    ("a key in a query string is not masked", "redact.py", "text = _QUERY.sub(lambda m: m.group(1) + MASK, text)", "pass"),
    # the Instantly client
    ("a batch over 1000 is allowed", "instantly.py", "if not 1 <= batch_size <= MAX_BATCH:", "if False:"),
    ("a campaign and a list may both be given", "instantly.py", "if bool(campaign_id) == bool(list_id):", "if False:"),
    ("the idempotency key is not sent", "instantly.py", 'body: dict[str, Any] = {"leads": chunk, "idempotency_key": key}', 'body: dict[str, Any] = {"leads": chunk}'),
    ("every batch shares one key", "instantly.py", 'return f"{prefix}-{index}-{digest}"[:MAX_KEY_CHARS]', 'return f"{prefix}"[:MAX_KEY_CHARS]'),
    ("an unknown column is sent as a top level field", "instantly.py", "custom[name] = value", "lead[name] = value"),
    ("a rejected batch stops the run", "instantly.py", "result.error = exc.kind", "raise"),
    ("a rejected key is recorded and the run goes on", "instantly.py", 'if exc.kind == "auth":', "if False:"),
    ("the Unibox limit is not kept", "instantly.py", "self._emails_window.take()", "pass"),
    ("the Unibox is read one page only", "instantly.py", 'nxt = body.get("next_starting_after")', "nxt = None"),
    ("several campaign ids send only the first", "instantly.py", 'params["ids"] = list(campaign_ids)', 'params["ids"] = campaign_ids[0]'),
    ("the bearer word is missing", "instantly.py", 'headers={"Authorization": f"Bearer {self._key}"}', 'headers={"Authorization": self._key}'),
    ("opportunities are read as zero", "instantly.py", 'opportunities=_int(row.get("total_opportunities")),', "opportunities=0,"),
    ("bounces are read from unsubscribes", "instantly.py", 'bounced=_int(row.get("bounced_count")),', 'bounced=_int(row.get("unsubscribed_count")),'),
    # deliverability: DNS and warmup
    ("the SPF lookup count is not checked", "dns_check.py", "if lookups > limit:", "if False:"),
    ("the SPF lookup limit is eleven", "dns_check.py", "SPF_LOOKUP_LIMIT = 10", "SPF_LOOKUP_LIMIT = 11"),
    ("includes are not counted through", "dns_check.py", "total += count_spf_lookups(query, target, nested[0], seen, _depth + 1)", "pass"),
    ("exists and ptr are not counted", "dns_check.py", 'COUNTED_TERMS = ("include", "a", "mx", "ptr", "exists", "redirect")', 'COUNTED_TERMS = ("include", "a", "mx", "redirect")'),
    ("two SPF records are accepted", "dns_check.py", "if len(spf) > 1:", "if False:"),
    ("an SPF record may end without all", "dns_check.py", 'elif last not in ("-all", "~all") and not any(', "elif False and not any("),
    ("a DMARC record needs no rua", "dns_check.py", 'if not tags.get("rua", "").lower().startswith("mailto:"):', "if False:"),
    ("DMARC p none is not flagged", "dns_check.py", 'elif policy == "none":', "elif False:"),
    ("an empty DKIM key counts as a key", "dns_check.py", 'return "key" if tags.get("p", "").strip() else "empty"', 'return "key"'),
    ("an MX target with no address passes", "dns_check.py", "if not leads_to_address(query, target):", "if False:"),
    ("a TXT behind a CNAME is not followed", "dns_check.py", 'for target in query(name, "CNAME")[:1]:', "for target in []:"),
    ("the ramp ignores the daily limit", "warmup.py", "    ceiling = min(cap, daily_limit)\n    return [", "    ceiling = cap\n    return ["),
    ("the first warmup day is skipped", "warmup.py", "for day in range(days)]", "for day in range(1, days + 1)]"),
    ("a start over the daily limit is clamped", "warmup.py", "if start > daily_limit:", "if False:"),
    # the weekly report
    ("the bounce alert needs no threshold test", "report.py", "if row.bounce_rate is not None and row.bounce_rate > bounce_alert_pct:", "if row.bounce_rate is not None and row.bounce_rate >= bounce_alert_pct:"),
    ("the default bounce threshold is five percent", "report.py", "DEFAULT_BOUNCE_ALERT_PCT = 2.0", "DEFAULT_BOUNCE_ALERT_PCT = 5.0"),
    ("the bounce rate divides by emails sent", "report.py", "booked, rate(bounced, contacted)", "booked, rate(bounced, sent)"),
    ("a rate with nothing contacted is zero", "report.py", "return None if whole <= 0 else part / whole * 100.0", "return 0.0 if whole <= 0 else part / whole * 100.0"),
    ("an unhealthy campaign status is silent", "report.py", "if s.status in UNHEALTHY_STATUSES:", "if False:"),
    ("the reply rate counts every reply", "report.py", "s.bounced, s.replies_unique, s.opportunities) for s in ordered]", "s.bounced, s.replies, s.opportunities) for s in ordered]"),
    ("the threshold is not range checked", "report.py", "if not 0 < bounce_alert_pct <= 100:", "if False:"),
    # reply triage and routing: idempotency on the reply id, suppression, the HighLevel calls
    ("quoted text is read as part of the reply", "triage.py", "text = strip_quoted(body)", "text = body"),
    ("a refusal is not checked before interest", "triage.py", "if _NOT_INTERESTED.search(text):", "if False:"),
    ("an unsubscribe request is not recognised", "triage.py", "if _UNSUBSCRIBE.search(text) or _UNSUBSCRIBE.search(subject):", "if False:"),
    ("the automatic reply flag is ignored", "triage.py", "if is_auto_reply or _OUT_OF_OFFICE.search(text) or _OUT_OF_OFFICE.search(subject):", "if _OUT_OF_OFFICE.search(text) or _OUT_OF_OFFICE.search(subject):"),
    ("a bounce notice is not recognised", "triage.py", "if _BOUNCE_SENDER.match(sender.strip()) or _BOUNCE_SUBJECT.search(subject):", "if False:"),
    ("a routed reply is routed again", "highlevel.py", 'if existing[2] in ("done", "skipped"):', "if False:"),
    ("the claim overwrites an existing row", "highlevel.py", "ON CONFLICT (reply_id) DO NOTHING", "ON CONFLICT (reply_id) DO UPDATE SET state = 'pending'"),
    ("a resumed reply makes its contact again", "highlevel.py", "contact_id = row[3] if row else None", "contact_id = None"),
    ("a duplicate opportunity is an error", "highlevel.py", 'if answer.get("code") == "OPPORTUNITY_NO_DUPLICATE":', "if False:"),
    ("the upsert sends tags", "highlevel.py", 'json_body={"locationId": self.location_id, "email": email, "source": source}', 'json_body={"locationId": self.location_id, "email": email, "source": source, "tags": []}'),
    ("the Version header is dropped", "highlevel.py", 'return {"Authorization": f"Bearer {self._token}", "Version": self.version}', 'return {"Authorization": f"Bearer {self._token}"}'),
    ("every reply is routed as interested", "highlevel.py", 'if c.category != "interested":', "if False:"),
    ("a failed reply is marked done", "highlevel.py", 'ledger.update(reply.id, state="failed", reason=exc.kind)', 'ledger.update(reply.id, state="done", reason=exc.kind)'),
    ("a rejected token is swallowed", "highlevel.py", 'if exc.kind == "auth":', "if False:"),
    ("an unsubscribe is not suppressed", "highlevel.py", "if suppression.add(reply.lead_email):", "if False:"),
    ("the opportunity name is not cut", "highlevel.py", '"name": name[:OPPORTUNITY_NAME_MAX],', '"name": name,'),
    ("the pipeline stage is never sent", "highlevel.py", 'body["pipelineStageId"] = self.stage_id', "pass"),
    # config and the command line
    ("a literal secret in the config is accepted", "config.py", "if isinstance(key, str) and key.lower() in LITERAL_SECRET_KEYS:", "if False:"),
    ("an environment name may be a value", "config.py", "if not isinstance(value, str) or not ENV_NAME.match(value):", "if not isinstance(value, str):"),
    ("an unknown config key is accepted", "config.py", "if unknown:", "if False:"),
    ("a report with alerts exits 0", "cli.py", "return 1 if rep.alerts else 0", "return 0"),
    ("a configuration error exits 0", "cli.py", "        return 2\n", "        return 0\n"),
    ("the suppression file is not saved after triage", "cli.py", "        sup.save(sup_path)\n        ledger.close()", "        pass\n        ledger.close()"),
    # prospect enrichment and segments
    ("a Hunter 451 is not read as claimed", "enrich.py", "if res.status == 451:", "if False:"),
    ("a Hunter 404 is an error", "enrich.py", "if res.status == 404:", "if False:"),
    ("the Hunter key is not sent", "enrich.py", 'headers={"X-API-KEY": self._key}', "headers={}"),
    ("a Hunter 403 is not an auth error", "enrich.py", "if res.status in (401, 403):", "if res.status in (401,):"),
    ("the Hunter key is in repr", "enrich.py", 'return f"Hunter(base_url={self.base_url!r})"', 'return f"Hunter({self._key})"'),
    ("a claimed address stays in the output", "enrich.py", 'if person.status == "claimed":', "if False:"),
    ("a claimed address is not suppressed", "enrich.py", "                suppression.add(address)", "                pass"),
    ("a company is looked up for every row", "enrich.py", "if domain not in companies:", "if True:"),
    ("a free mail domain is looked up as a company", "enrich.py", "if domain and domain not in FREE_MAIL_DOMAINS:", "if domain:"),
    ("a rejected Hunter key does not stop the run", "enrich.py", 'if exc.kind in ("auth", "credits"):', "if False:"),
    ("the enrichment run cap is not enforced", "enrich.py", "if len(rows) > run_cap:", "if False:"),
    ("the vendor overwrites a value the list holds", "enrich.py", 'if value and not (row.get(key) or "").strip():', "if value:"),
    ("a person without a company reads as not found", "enrich.py", "elif has_person:", "elif False:"),
    ("a company without a person reads as not found", "enrich.py", "elif has_company:", "elif False:"),
    ("a free mail address with no match reads as not found", "enrich.py", "elif company is None:", "elif False:"),
    ("the company country is never used", "enrich.py", '"country": fields["company_country"]})', '"country": ""})'),
    ("a blank segment value gets its own file name", "enrich.py", 'key = (row.get(column) or "").strip().lower() or "unknown"', 'key = (row.get(column) or "").strip().lower()'),
    ("segment values keep their case", "enrich.py", 'key = (row.get(column) or "").strip().lower() or "unknown"', 'key = (row.get(column) or "").strip() or "unknown"'),
    ("a missing segment column is accepted", "enrich.py", "if rows and column not in rows[0]:", "if False:"),
    ("a segment file name is the raw value", "enrich.py", 'safe = "".join(ch if ch.isalnum() else "_" for ch in key).strip("_") or "unknown"', "safe = key"),
    ("two segments may overwrite one file", "enrich.py", "while path in [p for p, _ in written]:", "while False:"),
    ("the enrichment run cap is not range checked", "config.py", 'raise ConfigError("enrichment.run_cap must be a whole number of at least 1")', "pass"),
    ("the suppression file is not saved after enrich", "cli.py", "    finally:\n        sup.save(sup_path)\n    out_names", "    finally:\n        pass\n    out_names"),
    ("enrich runs with no enrichment section", "cli.py", "    if not e:\n        raise ConfigError", "    if False:\n        raise ConfigError"),
]


def run_suite(workdir):
    res = subprocess.run([sys.executable, "-m", "pytest", "-x", "-q", "-p", "no:cacheprovider", "--tb=line"],
                         cwd=workdir, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)
    return res.returncode, res.stdout


def copy_tree(dest):
    """Lay the copy out like the repo: <tmp>/outbound/... and <tmp>/docs/cold-email-ops.md, so a test that reads the doc finds it."""
    inner = os.path.join(dest, "outbound")
    os.makedirs(inner)
    for name in ("outbound", "tests", "tools", "contracts", "examples", "pytest.ini"):
        src = os.path.join(ROOT, name)
        if os.path.isdir(src):
            shutil.copytree(src, os.path.join(inner, name), ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        elif os.path.exists(src):
            shutil.copy(src, inner)
    docs = os.path.join(REPO, "docs", "cold-email-ops.md")
    if os.path.exists(docs):
        os.makedirs(os.path.join(dest, "docs"))
        shutil.copy(docs, os.path.join(dest, "docs"))
    return inner


def one(item):
    name, fname, old, new, base = item
    with tempfile.TemporaryDirectory() as tmp:
        inner = copy_tree(tmp)
        path = os.path.join(inner, "outbound", fname)
        with open(path, "w", encoding="utf-8", newline="") as fh:
            fh.write(base[fname].replace(old, new))
        try:
            code, out = run_suite(inner)
        except subprocess.TimeoutExpired:
            return name, "caught", "(the suite hung)"
    failed = re.search(r"^FAILED (\S+)", out, re.M) or re.search(r"^(tests[\\/]\S+?):\d+: ", out, re.M)
    if code == 1:
        return name, "caught", failed.group(1) if failed else "?"
    return name, ("SURVIVED" if code == 0 else "ERROR"), out.strip().splitlines()[-1] if out.strip() else ""


def main():
    only = [a.lower() for a in sys.argv[1:] if not a.startswith("-")]
    base = {}
    for fname in {m[1] for m in MUTANTS}:
        with open(os.path.join(ROOT, "outbound", fname), encoding="utf-8") as fh:
            base[fname] = fh.read()   # universal newlines: a CRLF checkout must not make an anchor stale
    with tempfile.TemporaryDirectory() as tmp:
        inner = copy_tree(tmp)
        code, out = run_suite(inner)
    if code != 0:
        print("BASELINE FAILS, no mutant was run:\n" + out[-2000:])
        return 1
    todo, bad = [], 0
    for name, fname, old, new in MUTANTS:
        if only and not any(o in name.lower() for o in only):
            continue
        n = base[fname].count(old)
        if n != 1:
            print("STALE    %s (anchor found %d times)" % (name, n))
            bad += 1
        else:
            todo.append((name, fname, old, new, base))
    caught = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=JOBS) as pool:
        for name, verdict, detail in pool.map(one, todo):
            print("%-8s %s  [%s]" % (verdict, name, detail))
            if verdict == "caught":
                caught += 1
            else:
                bad += 1
    print("OUTBOUND MUTANTS: %d of %d caught, %d problem(s)" % (caught, len(todo), bad))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
