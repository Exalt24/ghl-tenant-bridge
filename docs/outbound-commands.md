# Outbound commands, one row each

*Moved out of the README. Each row is a command of the cold email toolkit in [outbound/](../outbound/README.md), tested against stand-in servers written from the vendors' documentation.*

| Command | What it does |
|---|---|
| `outbound` list hygiene | The `clean` command drops empty cells, syntax failures, role accounts, disposable domains, suppressed addresses and duplicates (case and plus tag aware) and prints a count per reason, which matched all 285 injected defects in a generated 2,000 row list on 2026-12-13. |
| `outbound` verification clients | The `verify` command runs MillionVerifier, NeverBounce and ZeroBounce behind one interface with four verdicts (valid, invalid, risky, unknown) and a documented word mapping, against stand-in servers written from each vendor's documentation, including their error and rate limit answers. |
| `outbound` Instantly client | The `upload` command adds leads to an Instantly campaign or lead list in batches of up to 1000 with an idempotency key per batch, and the client reads campaign analytics and Unibox replies, against a stand-in server written from the Instantly API v2 documentation. |
| `outbound` DNS and warmup | The `dns-check` command checks a sending domain's SPF (one record, strict ending, at most 10 lookups), DKIM key, DMARC policy with rua and MX, and `warmup` plans a 5, 10, 15, 20 a day ramp per inbox that never passes a stated daily limit. |
| `outbound` weekly report | The `report` command writes sends, bounce rate, reply rate and booked leads per campaign as text and CSV, with an alert line when a bounce rate is above a 2 percent threshold that can be changed. |
| `outbound` reply triage | The `triage` command classifies replies as interested, not interested, out of office, unsubscribe or bounce, routes interested ones to HighLevel as a contact plus an opportunity once per reply id, and writes unsubscribes to the suppression list the cleaner reads. |
