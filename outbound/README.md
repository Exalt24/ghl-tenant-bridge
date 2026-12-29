# outbound

Command line tools for the work behind a cold email program in Instantly.ai, Smartlead or Acquisity: list hygiene, prospect enrichment and segments, address verification, batch upload, DNS and warmup checks, the weekly report, reply routing into HighLevel, and campaign creation, sequences, leads, stats and reply webhooks for Smartlead and Acquisity. Python standard library only, built and tested against stand-in servers written from the vendor documentation.

The full guide, with every command, the verdict mappings, the sources with their read date and a measured run, is [docs/cold-email-ops.md](../docs/cold-email-ops.md). The commands have not been run against a real Instantly, MillionVerifier, NeverBounce, ZeroBounce, Hunter, HighLevel or Smartlead account. The one hand run test campaign in the guide went through the Instantly web app on a free trial, to my own inboxes, and carries no reply rate. The Acquisity client was run on 2026-12-19 against a free Acquisity workspace for its read calls, and its one campaign creation was refused by the service because sending was not set up; the Smartlead free trial sign-up stopped at a human check, so no Smartlead account exists.

## Tools

- `clean`: drops empty cells, syntax failures, role accounts, disposable domains, suppressed addresses and duplicates (case and `+tag` aware) and reports a count per reason.
- `enrich`: Hunter person and company details added to a cleaned list (job title, seniority, company, industry, employee band, country), one company lookup per domain, an address whose owner asked Hunter to stop processing it dropped and suppressed, and an optional split into one file per value of a column.
- `verify`: MillionVerifier, NeverBounce or ZeroBounce behind one interface with four verdicts: valid, invalid, risky, unknown.
- `upload`: Instantly lead lists and campaign leads in batches of up to 1000, one idempotency key per batch.
- `dns-check` and `warmup`: SPF, DKIM, DMARC and MX rules, and a daily send ramp that never passes a stated limit.
- `report`: sends, bounce rate, reply rate and booked leads per campaign as text and CSV, with an alert above 2 percent bounce.
- `triage`: classifies replies, sends interested ones to HighLevel as a contact and an opportunity once per reply id, and writes unsubscribes to the suppression list.
- `smartlead-create`, `smartlead-accounts`, `smartlead-stats`: a Smartlead draft campaign with its sequence, inboxes and leads in batches of up to 1000 with an idempotency key each, the connected inboxes, and the campaign counts. The campaign starts only with `--start`.
- `acquisity-create`, `acquisity-stats`: an Acquisity draft campaign through its asynchronous operations API (poll with backoff, a timed out batch never resent), a readiness report and the metrics. It has no launch call.
- `outbound.sendgrid` (library): sends through SendGrid only when our list and SendGrid's unsubscribes and bounces allow it, never twice after a server error; its signed events (ECDSA over the raw bytes) feed the same suppression file through `webhook-serve --vendor sendgrid`.
- `webhook-event`, `webhook-serve`: Smartlead and Acquisity reply and unsubscribe events, signature checked over the raw bytes inside a five minute window, routed once per event id through the same ledger and suppression list as `triage`.

## Run it

```
cd outbound
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements-dev.txt
.venv\Scripts\python -m pytest -q
.venv\Scripts\python -m outbound warmup --days 8
```

Expected: the suite passes, and the last command prints a ramp from 5 to 40 emails a day per inbox. A key is read only from the environment variable a JSON config names (`examples/config.example.json`), never from a file or the command line.

## Tests

`python -m pytest -q` runs the suite against nine stand-in HTTP servers, each with a positive control first, and seeded property tests for the cleaner, the retry loop, batching and routing. `python tests/mutants.py` breaks one guard per mutant and requires the suite to go red. The measured counts and their date are in the [guide](../docs/cold-email-ops.md#tests).

## Limits

The bulk file APIs of the three verification vendors are not built, so `verify` takes up to 200 addresses a run. The ledger supports one process at a time. The warmup ramp is a convention, not a vendor rule. The sources and what each stand-in assumes are in `contracts/<vendor>/SOURCE.md`.
