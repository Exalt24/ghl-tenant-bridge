# Cold email operations toolkit

The `outbound/` package is a set of command line tools for the work behind a cold email program run in Instantly.ai, Smartlead or Acquisity: cleaning a lead list, adding person and company details to a list and splitting it into segments, checking addresses with a verification vendor, uploading in batches, checking the sending domain's DNS, planning inbox warmup, writing the weekly report, routing interested replies into HighLevel, and creating a campaign with its sequence, leads and stats in Smartlead or Acquisity and receiving their reply webhooks.

It is built and tested against stand-in servers written from the vendor documentation. The commands have not been run against a real Instantly, MillionVerifier, NeverBounce, ZeroBounce, Hunter, HighLevel or Smartlead account, so no reply rate or booked meeting in this document comes from a real program. The exceptions are a hand run test campaign in the Instantly web app on a free trial, described under A test campaign in Instantly, and a short run of the Acquisity client against a free Acquisity workspace, described under Acquisity against the real service. Every other number below comes from a test run or a generated sample in this repository, with its date.

Status 2026-12-19: the tests, the stand-in servers and the mutation check all run offline, and the test suite takes under a minute on one machine. Nothing here needs an account to run.

## What each tool does

| Tool | Command | What it does |
|---|---|---|
| List hygiene | `clean` | Normalises addresses, then drops empty cells, syntax failures, role accounts, disposable domains, suppressed addresses and duplicates, and writes a count per reason |
| Enrichment and segments | `enrich` | Adds job title, seniority, company name, industry, employee band and country from Hunter to a cleaned list, one company lookup per domain, drops and suppresses an address whose owner asked Hunter to stop processing it, and can split the result into one file per value of a column |
| Verification | `verify` | Runs a short list through MillionVerifier, NeverBounce or ZeroBounce and writes one of four verdicts per address |
| Upload | `upload` | Creates an Instantly lead list or adds leads to a campaign in batches of up to 1000 with an idempotency key per batch |
| DNS check | `dns-check` | SPF (one record, strict ending, under 10 lookups), DKIM selector with a key, DMARC with a policy and rua, MX |
| Warmup plan | `warmup` | A day by day ramp per inbox that never goes above a stated daily limit |
| Weekly report | `report` | Sends, bounce rate, reply rate and booked leads per campaign, as text and CSV, with an alert above 2 percent bounce |
| Reply triage | `triage` | Classifies replies, sends interested ones to HighLevel as a contact and an opportunity, writes unsubscribes to the suppression list, once per reply id |
| Smartlead campaign | `smartlead-create`, `smartlead-accounts`, `smartlead-stats` | Creates a draft campaign, saves its sequence, attaches inboxes, uploads leads in batches and reads the counts; lists the connected inboxes |
| Acquisity campaign | `acquisity-create`, `acquisity-stats` | Creates a draft campaign through the asynchronous operations API, saves its sequence, uploads leads, reports readiness and reads the metrics; never launches |
| Reply webhooks | `webhook-event`, `webhook-serve` | Verifies the signature of a Smartlead or Acquisity event over the raw bytes, then routes a reply or suppresses an unsubscribe once per event id |
| SendGrid sending and events | `outbound.sendgrid`, `webhook-event`, `webhook-serve` | Sends one message only after our list and SendGrid's unsubscribes and bounces say yes, and turns signed hard bounce, spam report and unsubscribe events into suppression lines |

## Setup and tests

From the repository root:

```
cd outbound
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements-dev.txt
.venv\Scripts\python -m pytest -q
.venv\Scripts\python tests/mutants.py
```

The package uses only the Python standard library. `pytest` is the one development dependency. `dnspython` is needed only for `dns-check --server`, which asks a real name server.

## Commands

Every command runs from `outbound/`. A key is never given on the command line or written in a file: the JSON config (`examples/config.example.json`) names the environment variable that holds each key, a config that contains a literal `api_key`, `token`, `secret` or `password` is refused whole, and a key that was read is masked in every log line and never appears in an error message. A base URL that is not this machine needs `OUTBOUND_LIVE=1` and https, so a stand-in address left in a config cannot be mistaken for a real one.

### clean

```
python -m outbound clean sample/leads_2000.csv sample/clean.csv --suppression sample/suppression.txt --dropped sample/dropped.csv --report-csv sample/report.csv
```

Reads a CSV with an `email`, `e-mail` or `email address` column (or `--email-column`), keeps the other columns as they are, and writes the kept rows, the dropped rows with their row number and reason, and a count per reason. The checks run in a fixed order, so a row has one reason: empty, syntax, role account, disposable domain, suppressed, duplicate. A duplicate is the same mailbox under another spelling: the key is the lower case address with a `+tag` removed, so `Jane+promo@Acme.com` repeats `jane@acme.com`, and the first row is the one kept. Gmail dot folding is off unless the config turns it on, because on other providers `a.b@` and `ab@` are different people. The role list and the disposable domain list are configurable in the `hygiene` section of the config. The same cleaner works on a Google Sheets grid through `clean_grid` in `outbound/hygiene.py` (header row, then rows, short rows padded).

The suppression file holds one address or `@domain` per line. `triage` writes unsubscribes to it and `clean` reads it, so one file is the memory of who said no.

### enrich

```
python -m outbound --config examples/config.example.json enrich sample/clean.csv sample/enriched.csv --segment-by seniority --segment-dir sample/segments
```

The `enrichment` section of the config names the environment variable that holds the Hunter key (`HUNTER_API_KEY` in the example) and an optional `run_cap` (200 by default). For each row the command calls Hunter's Email Enrichment (`GET /v2/people/find`) and, once per domain, Company Enrichment (`GET /v2/companies/find`), and adds nine columns (the stand-in server in the tests serves Hunter's own example answers, kept in `contracts/hunter/person_find.doc.json` and `contracts/hunter/company_find.doc.json`): `first_name`, `last_name`, `job_title`, `seniority`, `company_name`, `industry`, `employees`, `country` and `enrich_status`. A value the list already holds is kept and only blanks are filled. The status is one of `enriched` (person and company found), `person_only`, `company_only`, `not_found`, `free_mail` (nothing found for a gmail.com style address, and no company lookup is made for those domains, since the company behind the domain is the mail provider, not the lead) or `error:<kind>` for a row whose call failed after its retries.

A 404 is a normal answer. A 451 means the person asked Hunter to stop processing their personal data, and the Hunter page says not to process such an address in any way, so the row is left out of the output and the address is added to the suppression file that `clean` and `triage` share. A rejected key stops the run, and the suppression file is saved before the error is reported. A list over `run_cap` is refused before any call, because both endpoints are limited to 15 requests a second and 500 a minute and the command makes one or two calls per row.

`--segment-by <column>` writes one CSV per value of that column (for example `seniority`, `industry` or `employees`) into `--segment-dir`, named after the output file, with a blank value going to `unknown` and the row order kept. A value that would give an unsafe or repeated file name is cleaned or numbered, so a segment file never leaves its folder and never overwrites another one. The enriched file is what `verify` and `upload` read next: `clean`, then `enrich`, then `verify`, then `upload` one segment at a time.
### verify

```
python -m outbound --config examples/config.example.json verify sample/clean.csv sample/verified.csv
```

The `verifier` section of the config names the vendor (`millionverifier`, `neverbounce` or `zerobounce`) and the environment variable that holds its key. All three clients share one interface and return one of four verdicts:

| Verdict | Meaning |
|---|---|
| valid | safe to send to |
| invalid | do not send: no such mailbox, a trap, a complainer or a throwaway |
| risky | deliverable with a known problem (catch all domain, role address, full mailbox): a small separate segment at most |
| unknown | the vendor could not tell: try again later, never treat as valid |

A vendor word the client has no row for becomes `unknown` and is marked unmapped. These are the mappings, and a test fails when this document and the code disagree.

MillionVerifier `result`:

<!-- mapping:millionverifier -->
| Vendor word | Verdict |
|---|---|
| `ok` | valid |
| `catch_all` | risky |
| `unknown` | unknown |
| `invalid` | invalid |
| `disposable` | invalid |

NeverBounce `result`:

<!-- mapping:neverbounce -->
| Vendor word | Verdict |
|---|---|
| `valid` | valid |
| `invalid` | invalid |
| `disposable` | invalid |
| `catchall` | risky |
| `unknown` | unknown |

ZeroBounce `status`:

<!-- mapping:zerobounce -->
| Vendor word | Verdict |
|---|---|
| `valid` | valid |
| `invalid` | invalid |
| `catch-all` | risky |
| `unknown` | unknown |
| `spamtrap` | invalid |
| `abuse` | invalid |
| `do_not_mail` | risky |

ZeroBounce `status` plus `sub_status`, where the sub status moves the result off the status default (the verdict follows the vendor page's "What to do" column: Safe to email, Review, Avoid, Do not add, Delete from list):

<!-- mapping:zerobounce-sub -->
| Status | Sub status | Verdict |
|---|---|---|
| `valid` | `role_based_accept_all` | risky |
| `invalid` | `mailbox_quota_exceeded` | risky |
| `do_not_mail` | `disposable` | invalid |
| `do_not_mail` | `mx_forward` | invalid |
| `do_not_mail` | `global_suppression` | invalid |
| `do_not_mail` | `toxic` | invalid |
| `do_not_mail` | `role_based` | invalid |
| `do_not_mail` | `role_based_catch_all` | invalid |
| `do_not_mail` | `possible_trap` | risky |

Limits and errors handled, from the vendor pages: MillionVerifier timeout is 2 to 60 seconds and a bad key comes back as `invalid_api_key`; NeverBounce returns errors inside a 200 as a `status` word (`auth_failure`, `throttle_triggered`, `temp_unavail`, `general_failure`, `bad_referrer`) and a `+` in an address must travel as `%2B`; ZeroBounce allows 80,000 requests in 10 seconds and blocks the key for one minute beyond that, so the client waits 60 seconds on a rate limit answer that names no time. An auth or credits error stops a batch at the first address. A wait longer than the cap (60 seconds) ends the call as `rate_limited` instead of sleeping.

Single address calls suit a handful of addresses. NeverBounce says its single check must not be used on a whole list (the account can be locked), and all three vendors point lists to their bulk file APIs, which are not built here. `verify` therefore refuses a list over `single_call_cap` (200 by default) before it sends anything.

### upload

```
python -m outbound --config examples/config.example.json upload sample/clean.csv --new-list "Q1 outreach" --batch-size 500
python -m outbound --config examples/config.example.json upload sample/clean.csv --campaign-id <campaign id>
```

Calls `POST /api/v2/lead-lists` and `POST /api/v2/leads/add`. A batch holds at most 1000 leads and goes to a campaign or a list, never both. Each batch gets an `idempotency_key` built from its position and a hash of its addresses, so sending the same file again sends the same keys and the vendor stores nothing twice (the page says a key is permanent, so two different batches never share one). Columns the lead object does not allow go into `custom_variables`, since the schema accepts no other properties. A rejected batch is recorded with its error and the next batch still runs; a rejected key stops the run. The command prints one line per batch with the vendor's own counts (uploaded, duplicates, blocklist, invalid).

### dns-check

```
python -m outbound dns-check send.example --records examples/zone_healthy.json
python -m outbound dns-check send.example --records examples/zone_broken.json
python -m outbound dns-check example.com --server 127.0.0.1:53 --selectors google,k1
```

`--records` reads a saved zone (a JSON object keyed `name|TYPE`), `--server` asks a name server. The rules are ported from the `hosting-lab/scripts/dns_check.py` check in my wordpress-elementor-lab repository and changed for a sending domain:

| Code | Severity | Rule |
|---|---|---|
| `SPF_MISSING` | fail | no SPF record |
| `SPF_MULTIPLE` | fail | more than one SPF record, so a receiver reads none |
| `SPF_ENDS` | fail | the record ends in `+all`, `?all`, `all` or no `all` at all (a `redirect=` stands in for an ending) |
| `SPF_LOOKUPS` | fail | more than 10 DNS lookups, counting `include`, `a`, `mx`, `ptr`, `exists` and `redirect` through nested includes (RFC 7208) |
| `DKIM_MISSING`, `DKIM_NO_KEY` | fail | no key under any selector tried, or a record whose `p=` is empty |
| `DMARC_MISSING`, `DMARC_MULTIPLE`, `DMARC_NO_POLICY` | fail | no record, two records, or no valid `p=` |
| `DMARC_NO_RUA` | fail | no `rua=mailto:` address, so nobody receives the reports |
| `DMARC_P_NONE` | warn | the policy only monitors |
| `MX_MISSING`, `MX_NO_ADDRESS` | fail | no MX, or an MX target with no address |

The exit code is 1 when any check fails and 0 otherwise.

### warmup

```
python -m outbound warmup --days 10 --inboxes 3 --cap 40 --limit 50
```

A pure function (`warmup_schedule` in `outbound/warmup.py`): start at 5 a day, add 5 a day, hold at the cap, never above the stated daily limit per inbox. A start above the limit is refused rather than clamped. The 5, 10, 15, 20 shape is a common practice and a planning aid, not a vendor rule: no vendor page read for this package prints a ramp, and the one warmup page read (ZeroBounce) gives a volume rule of about 0.1 percent of a typical daily send. Set the numbers to what the sending platform allows.

### report

```
python -m outbound report --analytics contracts/instantly/campaigns_analytics.doc.json --start 2026-12-07 --end 2026-12-13 --csv-out sample/weekly.csv
python -m outbound --config examples/config.example.json report
```

With `--analytics` it reads a saved `GET /api/v2/campaigns/analytics` answer; without it, it calls the endpoint for the period (default: the last 7 days). Definitions, all from fields of that answer:

| Column | Definition |
|---|---|
| sent | `emails_sent_count` |
| contacted | `contacted_count`, leads whose sequence has started |
| bounce rate | `bounced_count` / `contacted_count` |
| reply rate | `reply_count_unique` / `contacted_count` |
| booked leads | `total_opportunities`, a proxy: the answer has no field named for booked meetings |

A rate with nothing contacted is shown as `n/a`, never as zero. The alert fires when a bounce rate is strictly above the threshold (2 percent by default, `--threshold` or `report.bounce_alert_pct` to change it) and also for a campaign status of Account Suspended, Accounts Unhealthy or Bounce Protect. The exit code is 1 when there is any alert.

Why 2 percent: the one vendor page read for this report that states a figure (ZeroBounce, status codes) describes valid addresses as having "a very low bounce rate of under 2%", so a campaign above it is sending to a list that was not cleaned or from a domain that needs a look. It is a setting, not a rule from Instantly.

The numbers in the sample run below come from the example answer printed on Instantly's documentation page, not from any campaign.

### triage

```
python -m outbound --config examples/config.example.json triage --replies contracts/instantly/emails_list.doc.json
python -m outbound --config examples/config.example.json triage --campaign-id <campaign id>
```

Reads received emails from the Unibox (`GET /api/v2/emails`, 20 requests a minute, so the client keeps its own window and follows `next_starting_after`) and classifies each reply by plain rules in this order: bounce (a mailer-daemon sender or a delivery failure subject), unsubscribe, out of office (the Instantly auto reply flag or the text), not interested, interested, then Instantly's own interest label, then review. Quoted text and our own footer are removed first, so a lead who answers "sounds good" under a message that says "reply unsubscribe" is not unsubscribed, and "not interested" is checked before "interested".

An interested reply becomes a HighLevel contact (`POST /contacts/upsert`) and an opportunity (`POST /opportunities/`). The upsert never sends `tags`, because the HighLevel page says an upsert that matches replaces all of the contact's tags. A second opportunity for the same contact and pipeline is a 400 `OPPORTUNITY_NO_DUPLICATE` that carries the existing id, which the client reads as "already there". An unsubscribe goes to the suppression file that `clean` reads.

The ledger (`routed.db`, SQLite) holds one row per reply id with a primary key, claimed by one conditional insert, so a reply is routed once: a rerun reports `already done`, and a reply that failed in the middle resumes from the contact it already made. Delivery is at least once with a stored outcome per reply, not exactly once, and one process at a time is supported (there is no cross process lock).

### Smartlead and Acquisity campaigns

```
python -m outbound --config examples/config.example.json smartlead-accounts --page-size 100
python -m outbound --config examples/config.example.json smartlead-create --name "Q1 outreach" --sequence examples/sequence.example.json --leads sample/clean.csv --account-ids 101,102 --batch-size 500 --key-prefix q1
python -m outbound --config examples/config.example.json smartlead-stats --campaign-id 3023
python -m outbound --config examples/config.example.json acquisity-create --name "Q1 outreach" --sequence examples/sequence.example.json --leads sample/clean.csv --batch-size 500 --key-prefix q1
python -m outbound --config examples/config.example.json acquisity-stats --campaign-id <campaign id>
```

The `smartlead` section of the config names the environment variable that holds the key (`SMARTLEAD_API_KEY` in the example) and `acquisity` names the key variable and the workspace id variable. Both clients share one sequence file format (`examples/sequence.example.json`): up to 10 steps, each with `delay_days`, `subject` and `body`, the first step at 0 days, a wait of 0 to 90 days.

`smartlead-create` makes a draft (`POST /campaigns/create`), saves the steps (`POST /campaigns/{id}/sequences`), attaches the inboxes named by `--account-ids`, uploads the leads and prints one line per batch with the vendor's own counts. It starts the campaign only with `--start`, and Smartlead answers 400 to a start when no sending schedule is set, which the client reports as it is. Each POST carries an `X-Smartlead-Idempotency-Key` built from the campaign name or from the batch position and a hash of its addresses; a 409 means the first call is still running, and the client waits and asks again. A batch is at most 1000 leads and the settings that skip the vendor's block list, unsubscribe list and other campaigns are always sent as false. Smartlead can answer 200 with `ok: false` and `is_lead_limit_exhausted`, so the answer body is read and the run stops there. Columns the lead object does not allow go into `custom_fields`. `smartlead-accounts` exits 1 when any inbox has a failing connection. `smartlead-stats` reads `GET /campaigns/{id}/analytics`, where the counts arrive as strings.

`acquisity-create` works through Acquisity's operations API: a slow write answers 202 with a `Location` header, and the client polls `GET /v1/operations/{id}` at 1, 2 and 4 seconds (capped at 30) until the status is `succeeded` or `failed`, and reads the operation id from the header and refuses a header that names another operation. Adding leads needs an `Idempotency-Key`, and a batch whose dispatch says `timed_out` is recorded and never sent again, because the vendor page says it can still finish. The command ends by asking `GET .../validate` whether the draft is ready and prints what is missing. The client has no launch call on purpose: launching sends real email. It keeps its own window of 600 calls in 10 minutes, the limit for one token.

### Reply webhooks

```
python -m outbound --config examples/config.example.json webhook-event --vendor smartlead --secret-env SMARTLEAD_WEBHOOK_SECRET --payload contracts/smartlead/webhook_lead_unsubscribed.doc.json --headers sample/headers.json --at 1800000000 --no-highlevel
python -m outbound --config examples/config.example.json webhook-serve --vendor acquisity --secret-env ACQUISITY_WEBHOOK_SECRET --port 8787
```

`webhook-event` replays one saved delivery (the raw body and a JSON file of its headers) through the same code the server uses and prints the status and the answer; `--at` sets the clock, so a delivery signed in the past is judged as of that time. `webhook-serve` listens on `127.0.0.1` unless `OUTBOUND_LIVE=1` is set, answers GET with 405 and refuses a body over 1 MB.

Smartlead signs with the Standard Webhooks scheme (`webhook-id`, `webhook-timestamp`, `webhook-signature` as `v1,` and a base64 HMAC-SHA256 over `id.timestamp.body`, keyed by the bytes after `whsec_` decoded from base64). Acquisity signs with `X-Acquisity-Signature: t=<unix>,v1=<hmac_sha256(t.body)>`. The receiver checks the signature over the exact raw bytes before it parses anything, compares in constant time, accepts every `v1` value in the header, and refuses a timestamp more than five minutes away in either direction. A bad or stale signature is a 401 and nothing is read or written. An Acquisity `endpoint.verification` event is answered with its challenge. A reply is classified and routed through the same ledger as `triage`, under the id `smartlead:<id>` or `acquisity:<id>`, so a redelivery is `already done`; an unsubscribe event, or an Acquisity reply flagged do not contact, goes to the suppression file. A failure before the durable write is a 500 so the vendor sends the event again. The Acquisity key bytes of the HMAC (the secret string as shown, digest in hex) are ASSUMED, because its page gives the format and not those two details.

### SendGrid

`outbound.sendgrid.SendGrid.send` is a library call, with a plain text body or a dynamic template. It looks the address up in our suppression file, then in SendGrid's global unsubscribes and bounces, and copies a hit on SendGrid's side into our file. `POST /v3/mail/send` is repeated only after a 429. After a 5xx or a lost reply the message may already be on its way, so the failure is reported and nothing is sent twice.

```
python -m outbound --config examples/config.example.json webhook-serve --vendor sendgrid --secret-env SENDGRID_WEBHOOK_PUBLIC_KEY --port 8788 --no-highlevel
```

The variable holds the verification key from SendGrid's Mail Settings, which is a public key and needs the `cryptography` package. The signature is ECDSA with SHA-256 over the timestamp header followed by the raw bytes. A hard bounce, a spam report and either kind of unsubscribe go to the suppression file, a block does not. No time window is applied, since adding an address twice changes nothing. It is built and tested against stand-in servers written from the vendor documentation, and no SendGrid account was used.

## Where each call comes from

Every vendor page below was read on 2026-12-13 (Hunter on 2026-12-15, Smartlead and Acquisity on 2026-12-19, SendGrid on 2026-12-29) with `Operations/tools/webread/webread.cjs` in a real browser. The fixtures that came from them are tagged `doc` (copied or derived from the page) or `ASSUMED` (the page does not say) in `outbound/contracts/<vendor>/SOURCE.md`. No fixture is `observed`: none came from a real account.

| Call | Page |
|---|---|
| MillionVerifier single check and credits | https://developer.millionverifier.com/ |
| NeverBounce single check | https://developers.neverbounce.com/reference/single-check |
| NeverBounce errors, authentication, usage guidelines, account info | https://developers.neverbounce.com/reference/error-handling , https://developers.neverbounce.com/reference/authentication , https://developers.neverbounce.com/reference/usage-guidelines , https://developers.neverbounce.com/reference/account-info |
| ZeroBounce validate | https://www.zerobounce.net/docs/email-validation-api-quickstart/v2-validate-emails |
| ZeroBounce credits, status codes, warmup | https://www.zerobounce.net/docs/email-validation-api-quickstart/v2-credit-balance , https://www.zerobounce.net/docs/email-validation-api-quickstart/v2-credit-balance-response , https://www.zerobounce.net/docs/email-validation-api-quickstart/v2-status-codes , https://www.zerobounce.net/docs/frequently-asked-questions/email-warmup |
| Instantly authorization and rate limit | https://developer.instantly.ai/getting-started/authorization , https://developer.instantly.ai/getting-started/rate-limit |
| Instantly create lead list | https://developer.instantly.ai/api-reference/leadlist/create-lead-list.md |
| Instantly add leads in bulk | https://developer.instantly.ai/api-reference/lead/add-leads-in-bulk-to-a-campaign-or-list.md |
| Instantly campaign analytics | https://developer.instantly.ai/api-reference/campaign/get-campaigns-analytics.md |
| Instantly Unibox emails | https://developer.instantly.ai/api-reference/email/list-email.md |
| Instantly lead labels | https://developer.instantly.ai/api-reference/leadlabel/list-lead-label.md |
| Hunter email enrichment and company enrichment, read 2026-12-15 | https://hunter.io/api-documentation/v2 |
| Smartlead API: introduction, authentication, rate limits, errors, idempotency, create campaign, sequences, add leads, email accounts, analytics, status, webhooks and signing, read 2026-12-19 | https://api.smartlead.ai/introduction , https://api.smartlead.ai/openapi/core.json , https://api.smartlead.ai/guides/rate-limits , https://api.smartlead.ai/guides/error-handling , https://api.smartlead.ai/guides/webhook-integration |
| Smartlead base URL of the API | https://server.smartlead.ai/api/v1 |
| Smartlead free trial sign-up, stopped at a human check | https://app.smartlead.ai/sign-up/ |
| Acquisity API: authentication, rate limits, scopes, errors, webhooks, read 2026-12-19 | https://developer.acquisity.ai , https://developer.acquisity.ai/authentication , https://developer.acquisity.ai/rate-limits , https://developer.acquisity.ai/scopes , https://developer.acquisity.ai/guides/errors , https://developer.acquisity.ai/guides/webhooks |
| Acquisity operations, campaigns, leads, metrics and the agent page, read 2026-12-19 | https://api.acquisity.ai/openapi.json , https://www.acquisity.ai/developers.md |
| SendGrid mail send, global suppression, bounce, events, webhook signing and the library that verifies it, read 2026-12-29 | https://www.twilio.com/docs/sendgrid/api-reference/mail-send/mail-send , https://www.twilio.com/docs/sendgrid/api-reference/suppressions-global-suppressions/retrieve-a-global-suppression , https://www.twilio.com/docs/sendgrid/api-reference/bounces-api/retrieve-a-bounce , https://www.twilio.com/docs/sendgrid/for-developers/tracking-events/event , https://www.twilio.com/docs/sendgrid/for-developers/tracking-events/getting-started-event-webhook-security-features , https://github.com/sendgrid/sendgrid-python/blob/main/sendgrid/helpers/eventwebhook/__init__.py |
| HighLevel upsert contact | https://marketplace.gohighlevel.com/docs/ghl/contacts/upsert-contact |
| HighLevel create opportunity | https://marketplace.gohighlevel.com/docs/ghl/opportunities/create-opportunity |

Items the pages do not state, and which the stand-ins therefore assume: the MillionVerifier result words other than the bulk status names and the wording of its errors other than `invalid_api_key`; the HTTP code and body of a ZeroBounce rate limit and of its errors; the body layout of the HighLevel duplicate opportunity answer (a top level `code` and `meta.existingId`); whether an Instantly Unibox `i_status` reads with the same meanings as `lt_interest_status`; the NeverBounce answer layout, since its response example is an interactive widget that was not saved; the body of Hunter's 451, 429 and 401 answers, which its enrichment page does not print (the client reads the status code only). `outbound/contracts/*/SOURCE.md` lists each one. For Smartlead that includes whether a reply payload says it is an auto reply (it does not, so every reply is read as a person's), and for Acquisity the content of the `result` of a finished campaign creation and the key bytes of the webhook HMAC.

## Measured run on a generated 2,000 row list

Measured 2026-12-13 on Windows with Python 3.13.14. The generator makes 2,000 invented rows with an exact number of each defect (every row has one defect), and the cleaner is run over them:

```
python tools/make_sample_list.py --out sample
wrote 2000 rows to sample; injected defects: empty 15, syntax 60, role_account 50, disposable_domain 40, suppressed 50, duplicate 70

python -m outbound clean sample/leads_2000.csv sample/clean.csv --suppression sample/suppression.txt --dropped sample/dropped.csv --report-csv sample/report.csv
rows in         2000
rows kept       1715
rows dropped     285
  empty                  15
  syntax                 60
  role_account           50
  disposable_domain      40
  suppressed             50
  duplicate              70
```

The counts equal the injected defects reason by reason (a test asserts it for four seeds), and the clean file holds 1,715 rows. The run took 0.13 seconds.

The other tools on the example inputs in this repository (2026-12-13):

```
python -m outbound dns-check send.example --records examples/zone_broken.json
FAIL  SPF_LOOKUPS: the SPF record needs 11 DNS lookups, the limit is 10, so receivers return a permanent error
FAIL  DKIM_MISSING: no DKIM key under any of the selectors tried: google, selector1, selector2, k1, default, s1, s2
WARN  DMARC_P_NONE: the DMARC policy is p=none, which only monitors
FAIL  DMARC_NO_RUA: the DMARC record has no rua=mailto: address, so no one receives the reports
FAIL  MX_NO_ADDRESS: the MX target mx.send.example has no address
send.example: 4 failure(s), 1 warning(s)

python -m outbound warmup --days 10 --inboxes 3 --cap 40 --limit 50
 day  per inbox  all inboxes
   1          5           15
   2         10           30
   3         15           45
   4         20           60
   5         25           75
   6         30           90
   7         35          105
   8         40          120
   9         40          120
  10         40          120
ceiling 40 a day per inbox, reached on day 8

python -m outbound report --analytics contracts/instantly/campaigns_analytics.doc.json --start 2026-12-07 --end 2026-12-13
Weekly cold email report, 2026-12-07 to 2026-12-13

BOUNCE ALERT My Test Campaign: 4.2% over the 2.0% threshold (50 of 1200 contacted)

campaign                      status       contacted    sent  bounce   reply  booked
------------------------------------------------------------------------------------
My Test Campaign              Active            1200    5000    4.2%   23.3%      10
------------------------------------------------------------------------------------
TOTAL                                           1200    5000    4.2%   23.3%      10

Booked leads are the opportunities Instantly counted in the period. Rates are per contacted lead.
```

## A test campaign in Instantly

On 2026-12-13 I ran one test campaign by hand in the Instantly web app on its free 14 day trial, which takes no card. One Gmail inbox was connected with an app password, three of my own addresses were imported as leads with Instantly's own verification switched on, a one step sequence was written in the editor, the sending schedule was set and the campaign was launched. The Activity log lists two emails sent from the connected inbox to two of my addresses, and I paused the campaign after those two. The same message is in the inbox's sent folder.

![The Instantly analytics page of the test campaign, paused, with two emails sent and the recipient addresses blurred](instantly-test-campaign.png)

The run covers connecting an inbox, importing and verifying leads, writing a sequence, setting the schedule, launching, pausing and reading the sends in the log. Warmup stayed off, the three addresses are mine, and the `outbound` commands were not pointed at this account: they work from the vendor documentation and the stand-in servers above.

## A sample sequence in Instantly

The same trial account holds a second campaign, never launched and with no leads, that carries a sample three step sequence written in the Instantly editor. Step 1 has two subject lines on the same body so one change is tested at a time: "Who answers new enquiries at {{companyName}}?" and "Quick question about enquiries at {{companyName}}". Step 2 goes out after 3 days and adds one detail, the reply goes out in the business's own voice and anything it cannot answer goes to a person. Step 3 goes out after 4 more days, says it is the last note and asks for one word back. Each step uses the first name and company name variables, and the follow ups keep the subject of step 1.

![The Instantly editor with the two subject lines of step 1, a 3 day wait and step 2 below](instantly-sample-sequence.png)

The offer in the copy is a stand-in example. No lead was added to this campaign, so which subject line wins is not measured.

## Acquisity against the real service

On 2026-12-19 a free Acquisity account was made with the project mailbox (no card, no human check), a workspace API key was created, and the `Acquisity` client in this package was pointed at the real API with `OUTBOUND_LIVE=1`. `me()` returned the workspace and its scopes, `sending_accounts()` followed the 202 and the operation to an empty list with the warning "Sending isn't set up for this workspace.", and `acquisity-create` exited 1 with `failed_precondition`, because on the free plan a draft campaign cannot be created until sending is set up (buying ready-warmed inboxes or connecting an own mailbox), which was not done. So no campaign was created, and setting a sequence, adding leads, reading metrics, creating a webhook and the webhook signature were never run against the real service. The full list of calls, with what each answered, is in `docs/evidence/acquisity-real-calls-2026-12-19.md`.

## Smartlead and the human check

The same day I tried the free 14 day Smartlead trial at https://app.smartlead.ai/sign-up/ with the project mailbox. The form has a Cloudflare "Verify you are human" box that stayed unchecked and left the Create Now button disabled, so no account and no key exist, and that box is a person's click, not something this package works around. The screenshot of the form is `docs/evidence/smartlead-signup-human-check-2026-12-19.png`. The Smartlead client, its stand-in server and the receiver are therefore written from the documentation alone and no command has touched a real Smartlead account.

## Tests

Measured 2026-12-23 on one Windows machine: 1,141 tests pass in 32 to 38 seconds with `python -m pytest -q` from `outbound/`, and 210 of 210 mutants are caught by `python tests/mutants.py`. The mutant run was done in four quarters with `--part=1/4` to `--part=4/4` and two or three suites at a time (`MUTANT_JOBS`), because the whole run opens enough local connections to use up the machine's free ports; it was not timed as one run. One quarter first showed a survivor (a config test that passed because its sample variable name was too short to be valid), the test was fixed, and that mutant was run again and caught. The 2026-12-15 figures were 904 tests and 125 of 125 mutants. On 2026-12-23 two of those mutants were found to survive on the GitHub Actions runner; two tests were added and the counts there are 1,140 tests and 209 of 209 mutants.

- Each stand-in server (one per vendor, in `outbound/tests/fakes/`) is a real HTTP server on a free port, and every fixture that uses one runs a positive control first: a valid request built with plain `urllib` must be accepted, and a wrong key refused, before any test may rely on a refusal.
- The cleaner has a seeded property test (150 seeds, rows with case, plus tag, bracket and role variations): no kept address is a duplicate, suppressed, disposable, a role account or malformed, every row is either kept or dropped with one reason, and cleaning the output again drops nothing.
- The HTTP retry loop has a seeded property test against a model of the expected waits for any sequence of 429, 500 and success answers. Upload batching has one for batch bounds, order, and a rerun that stores nothing new. Routing has one with random faults and reruns: one contact and one opportunity per interested lead, nothing created twice.
- `tests/mutants.py` copies the package, breaks one guard per mutant (role filter, dedupe, bounce threshold, suppression, idempotency, SPF lookup count, vendor mapping, batch cap, key masking, retry and rate limit handling and more) and requires the suite to go red for each. A mutant whose anchor text is gone fails the run as stale.
- The Smartlead and Acquisity clients, the webhook receiver and the seven new commands add 234 tests: refusals for a bad key, a rate limit, a duplicate lead, a lead allowance that ran out, a 409 from a call still running, an empty answer, a timed out batch and an operation that fails; a 60 seed property test of the receiver (a delivery is applied once, a bad signature never changes anything, a replay is `already done`); and a test per command through `main` and one through a real `webhook-serve` process.
- A docs test fails when the mapping tables above differ from the code, when a command in this document names a subcommand or option that does not exist, or when this document says a vendor integration is verified or in production.

## Limits

- The commands were not run against a real Instantly, MillionVerifier, NeverBounce, ZeroBounce, Hunter, HighLevel or Smartlead account; only the one hand run test campaign above touched a real Instantly account, and only the Acquisity client's read calls and one refused campaign creation touched a real Acquisity workspace. The calls are written from the vendor pages and checked against stand-ins that follow the same pages; what a real account does that the pages do not say is not known.
- Smartlead: no account exists, so its answers are the documentation's examples. Sequence variants, schedules, client keys, lead categories, the master inbox and creating a webhook signing secret are not built, and `smartlead-create` leaves a campaign as a draft unless `--start` is given.
- Acquisity: a campaign cannot be created on a workspace with no sending set up, so the `result` of a finished campaign creation is assumed to carry an id. The client has no launch call, no inbox setup and no use of the vendor's MCP server.
- The webhook receiver handles one delivery at a time under a lock, listens on the local machine unless `OUTBOUND_LIVE=1` is set, and does not terminate TLS: a public address needs a proxy in front.
- Hunter enrichment: the client has no credits call and states no cost per lookup, since the enrichment page does not give one. Seniority and employee band are copied as Hunter sends them, never mapped, and a person Hunter does not know stays `not_found`: no scraping or guessing of titles is done.
- The bulk file APIs of the three verification vendors are not built. Single address calls are capped at 200 addresses a run.
- NeverBounce has no credits call here (its answer shape is not on the pages read).
- Instantly: campaign creation, sequences and the inbox account endpoints are not built (they are built for Smartlead and Acquisity). The weekly report uses opportunities as its booked count.
- HighLevel: pipeline and stage ids come from environment variables named in the config, and tags are never written.
- The ledger supports one process at a time.
- The warmup ramp is a convention, not a vendor rule.
