# GHL Tenant Bridge

[![CI](https://github.com/Exalt24/ghl-tenant-bridge/actions/workflows/ci.yml/badge.svg)](https://github.com/Exalt24/ghl-tenant-bridge/actions/workflows/ci.yml)

![Offline capture and drain](docs/screenshots/offline-drain.gif)

*One unedited recording: the signal drops, four photos queue locally, then the queue drains to empty on its own.*

Multi-tenant GoHighLevel to Supabase bridge with a [pull sync](#pull-sync-from-highlevel) for contacts and opportunities, a webhook receiver, PostGIS storm matching and an offline photo capture queue. It does keyless geocoding and county parcel lookup. The HighLevel sandbox builds (a lead welcome workflow with a Make.com scenario, a pipeline, funnel and course, custom fields and calendars, a snapshot, white label and single sign on, a Voice AI receptionist and a lead follow-up), with what each one measured and what it could not do, are written up in [docs/sandbox-builds.md](docs/sandbox-builds.md).

Built by driving the real APIs rather than reading about them. **Measured numbers were measured on this machine, browser and iOS facts are cited from vendor docs, and unimplemented things are listed as gaps.**

- **15 test suites that print a count, 363 counted assertions in all.** They run against a real Postgres, a real browser, live third-party APIs and, for the sync and the webhook route, stand-in servers. The published-keys diff and the live tenant isolation check report pass or fail. The edge worker has its own tests. Per-suite counts are under Tests.
- The suites that touch a live service run a **positive control before the negative test**, so a broken request cannot pass for a refusal.
- **Register, stated plainly:** the Next.js app runs locally. The transport and RLS suite was written and run against a hosted Supabase project, which the free plan had paused by 2026-12-24, so the pull sync and the Android run below used the local Supabase stack (`npx supabase start`).

---

## The offline queue, actually working

A roofer stands on a roof with no signal. He takes four photos and drives away. Nothing may be lost. Nothing may be sent twice.

The recording at the top shows the signal dropping and four photos queueing on the device. When the signal returns, the queue drains to empty on its own. `tests/offline-drain.e2e.mjs` asserts that the server received nothing while offline, then checks the server's own counter after the drain.

Screenshots, test output and design reasoning: [docs/offline-queue.md](docs/offline-queue.md).

### Run on an Android emulator

On 2026-12-24 the production build of `/capture` ran in Chrome 113 on an Android 14 emulator, against the local Supabase stack. The emulator was not a physical phone, and the photo came from its virtual camera.

| Step | What the screen and the server showed |
|---|---|
| [Sign in](docs/screenshots/android-emulator/1-signed-in.png) | Photos go to Supabase. |
| [Airplane mode on, tunnel to the PC removed, page reloaded](docs/screenshots/android-emulator/2-offline-reload.png) | The page loads from the service worker and still routes to Supabase. |
| [Photo taken with the camera](docs/screenshots/android-emulator/3-photo-taken-offline.png) | Queued on the device. No row and no object on the server. |
| [Chrome force-stopped and reopened, still offline](docs/screenshots/android-emulator/4-queued-after-browser-killed.png) | The photo is still queued. |
| [Airplane mode off, nothing touched](docs/screenshots/android-emulator/5-reconnected-queue-empty.png) | The queue is empty. One `field_captures` row and one 27,058 byte storage object, received 65 seconds after capture. |

The run needed one fix first. A page reloaded with no signal could not look up the user's organisation, so it routed captures to the demo sink. The last answer is now kept on the device (`src/lib/org-cache.ts`); RLS still decides what may be written.

---

## Pull sync from HighLevel

`scripts/ghl-sync.mjs` pulls one sub-account's contacts and opportunities through HighLevel API v2 into Postgres. Rows are upserted on the location and HighLevel id, and the cursor is saved after each page, so a stopped run continues where it was.

```bash
GHL_PIT=... node --env-file=.env.local scripts/ghl-sync.mjs --location <id>   # --page-size, --max-pages, --only
```

Run on 2026-12-24 against a HighLevel developer account, into the local Supabase stack:

| Run | Read back from Postgres |
|---|---|
| Sub-account B, page size 3, stopped after one page | 3 contacts, 3 opportunities, cursor saved |
| Resumed | 10 contacts, 7 opportunities, all 7 pointing at a pulled contact |
| Two more full pulls | 10 and 7, no duplicates |
| Sub-account A | 1 contact, 0 opportunities |

A separate query to HighLevel returned the same ids for both. The webhook route, on the built app, answered 401 without the shared secret, processed a delivery I built from a sandbox contact, and answered `duplicate` to the replay. HighLevel itself did not send that delivery.

The sync runs by hand, one way, with no schedule. It does not remove rows for records deleted in HighLevel (the webhook's delete events do).

---

## The finding worth reading first

**HighLevel announced that the legacy `X-WH-Signature` webhook header is deprecated on 2026-09-01.** From
that date webhooks are signed only with `X-GHL-Signature` (Ed25519). Any integration
verifying just the legacy RSA header stops validating then (announced by the vendor, not observed here).

This bridge is dual-path and prefers Ed25519, and it **fails closed** on a legacy signature after the sunset. `GET /api/webhooks/ghl` reports `daysUntilLegacySunset`. The cutover is an ops number rather than a memory.

Source: [HighLevel Webhook Integration Guide](https://marketplace.gohighlevel.com/docs/webhook/WebhookIntegrationGuide/)

---

## What is in here

| Path | What it is |
|---|---|
| `src/app/capture/page.tsx` | The field capture surface. Downscales, stamps GPS at capture, queues locally. |
| `src/lib/outbox.ts` | The queue. UUIDv7 keys minted at capture, single-flight flush, proof-of-write guard. |
| `src/lib/outbox-storage-browser.ts` | OPFS for bytes, IndexedDB for metadata, with a fallback because Safari lacked `createWritable` until 26. |
| `src/lib/outbox-runtime.ts` | Registers the flush triggers, page-driven because iOS has no background path. |
| `src/lib/outbox-transport-*.ts` | The Supabase transport (row count from a PostgREST `.select()`) and a reference HTTP one. |
| `supabase/migrations/0002_postgis.sql` | Spherical storm-to-property matching. Generated geography columns, GiST, `SECURITY INVOKER` so RLS applies. |
| `supabase/migrations/0005_farm_lists.sql` | Farm lists of GPS points and polygons: every plot gets a status and a reason code, and `plot_overlaps` gives hectares and percent against a reference layer on geography. See [Farm lists](#farm-lists). |
| `src/lib/geocode.ts` | US Census geocoding, keyless. Honest that it returns a block-face interpolation, not a rooftop. |
| `src/lib/parcels.ts` | County ArcGIS parcel lookup. Envelope-only, because a point query silently matches nothing. |
| `src/lib/ghl-sync.ts` | The pull sync: paging, retry on 429 and 5xx, a saved cursor, refusal of another location's records. |
| `src/lib/ghl-signature.ts` | Dual Ed25519 / legacy-RSA verification, sunset-aware, fails closed. |
| `src/lib/ghl-oauth.ts` | OAuth install, rotating refresh, agency-to-location exchange. Proven live. |
| `src/lib/noaa.ts` / `src/lib/swdi.ts` | Live NWS alerts and historical hail via NCEI SWDI, both keyless. |
| `src/app/api/webhooks/ghl/route.ts` | The receiver: verify, replay window, tenant resolve, idempotency, apply contact and opportunity events, retry a failed one, dead-letter. |
| `edge/` | A Cloudflare Worker that verifies GHL's Ed25519 signature, stores each delivery once in D1 and forwards it through a Queue with a dead letter queue. A Hono app serves the webhook route and a bearer-protected admin API, a Cloudflare Workflow replays a dead delivery with retries and backoff, and Drizzle ORM covers the D1 reads and a PostgreSQL export. Its own tests, including real workerd. See [edge/README.md](edge/README.md). |
| `relay/` | A Python and Flask relay: takes a GoHighLevel lead delivery and fans it out to Slack, a Make webhook, Meta Conversions API and Google Sheets, at least once, with a stored outcome per sink, on SQLite or Postgres. It also pulls ad spend from Meta Insights and Windsor.ai, receives Fathom webhooks and reconciles a payments CSV. Built against the vendors' documented contracts and tested with local stand-in servers written from their saved pages, plus one check of the Google Sheets calls with my own sign-in and one Conversions API run against my own Meta dataset in test mode, where Meta answered `events_received: 1`. See [relay/README.md](relay/README.md) and the runnable [cutover demo](relay/docs/demo.md). |
| `leaddesk/` | A lead desk on Postgres, the lead management core of a CRM: CSV import that skips a person already on the desk by normalised phone or email (counts per batch), search by any spelling or the last digits of a phone number, prospect to lead conversion that is safe when run twice at once, pipeline stages with a step graph, assignment to active agents, append only notes and one open callback per lead, and call recordings stored by reference and linked to the CRM lead that owns the caller's number. 110 tests on PostgreSQL 17 on 2026-12-23 and 42 of 42 breakages caught on 2026-12-18; the rules are in the database as well as the code, and a test inserts past the code to prove each. No HighLevel or dialer calls, no web screen. See [leaddesk/README.md](leaddesk/README.md). |
| `pipedrive/` | A read only report on a Pipedrive pipeline: per stage, deals nobody has contacted, deals with no next step and deals that have stalled. Written from the v2 API reference and tested against a stand-in server with made-up deals. See [pipedrive/README.md](pipedrive/README.md). |
| `accessmigration/` | A legacy Microsoft Access file moved into PostgreSQL and HighLevel: duplicates merged, bad rows rejected with a reason, every source row accounted for, an Excel exceptions report and a contact upsert read back one by one. A made-up sample `.mdb` with tables, a relationship and saved queries is included; on 2026-12-31 the push ran twice against my developer sandbox and the second run created no duplicate. See [accessmigration/README.md](accessmigration/README.md). |
| `salesreport/` | A sales morning report from HighLevel (a daily KPI report and sales dashboard page): per salesperson new, contacted and uncontacted leads, calls, follow-ups, overdue tasks, quotes, sales, solar kW and battery kWh and target progress, with the problems written as sentences, as one page and an Excel workbook. Read only; 17 tests and 17 of 17 broken rules caught on 2026-12-30, run on invented data and against my developer sandbox. See [salesreport/README.md](salesreport/README.md). |
| `followupboss/` | A Follow Up Boss setup kit: a plan file of templates and follow up sequences loaded through the API, an open house QR sign-in page on a Cloudflare Worker that starts a follow up only with consent, an unsubscribe page, a scheduled job that retries failures, records consent, pauses plans that may no longer send and writes a weekly count, and a generated build sheet with every step to go live. On 2026-12-31 it passed 52 of 52 checks on my own trial account with made-up people and ready made stand-in plans. See [followupboss/README.md](followupboss/README.md). |
| `zohoprojects/` | Zoho Projects time logging and an hours and cost report per task list against the approved hours, written from Zoho's API documentation and tested against a stand-in server. See [zohoprojects/README.md](zohoprojects/README.md). |
| `infra/` | Terraform for the relay on AWS Fargate behind an application load balancer (ALB), with RDS Postgres and Cognito sign-in for its human routes (tested against a local emulator, never against AWS). Checked with an offline plan, 32 guard test runs and 68 mutants. See [infra/README.md](infra/README.md). |
| `graphql/` | Hasura GraphQL Engine over the PostGIS schema, with a per-organisation permission rule and a smoke test against real containers. See [graphql/README.md](graphql/README.md). |
| `sms-provider/` | Sends HighLevel custom provider texts through an Android SMS gateway, with a signature check. One real text on 2026-11-10. See [docs/sms-through-a-gateway.md](docs/sms-through-a-gateway.md). |
| `outbound/` | Python command line tools for a cold email program in Instantly.ai, Smartlead or Acquisity, with Hunter enrichment and a signed reply webhook receiver, built and tested against stand-in servers written from the vendor documentation, with 1,140 tests and 209 of 209 mutants caught on 2026-12-23. A hand run Instantly test campaign (2026-12-13) and the Acquisity client's read calls against a free workspace (2026-12-19, campaign creation refused: sending not set up) are the only real runs. See [outbound/README.md](outbound/README.md), [docs/cold-email-ops.md](docs/cold-email-ops.md) and [docs/outbound-commands.md](docs/outbound-commands.md). |
| `docs/lead-followup.md` | A HighLevel lead follow-up (opportunity, task, email, reminder that stops on a reply, a booking or an opt out) with its handover and limits, plus `tests/lead_followup_live.py`, the checker `tests/ghl_lead_followup.py` and six saved runs in `docs/test-runs/`. |
| `docs/base44-quote-intake.md` | A quote form on a Base44 app (free plan) sends each request through a Base44 backend function to HighLevel as a contact, a note and an opportunity; on 2026-12-15 three test requests were read back through the HighLevel API in a HighLevel developer sub-account, 3 of 3 passed. |
| `docs/voice-vendor-comparison.md` | A build or buy memo for an AI call line across several brands: Vapi, Retell, HighLevel Voice AI and a SIP build on Twilio, with each price read from the vendor's page on 2026-12-13, a 9,000 minute example and a payback case. |
| `docs/` | `INTEGRATION_CONTRACT.md` and `DEMO_PORTABILITY.md`. |

---

## Measured facts

The numbers here were measured on this machine, except browser and iOS facts cited from vendor docs. The full list, with the geocoding, parcel, browser and HighLevel findings, is in [docs/MEASURED_FACTS.md](docs/MEASURED_FACTS.md).

---

## Tests

```bash
sh tests/run_all.sh               # everything

node tests/signature.test.mjs      # 19  real crypto, both directions
node tests/workflow-auth.test.mjs  # 22  constant-time, downgrade guard
node tests/noaa.test.mjs           # 17  live NWS API
node tests/swdi.test.mjs           # 23  live SWDI, bbox proven both ways
node tests/geo.test.mjs            # 31  live Census + live county parcels
node tests/outbox.test.mjs         # 56  state machine, all deps injected
node tests/outbox.browser.mjs      # 33  real Chromium, survives a reload
node tests/ghl-sync.test.mjs       # 12  stand-in HighLevel and PostgREST, 30 random worlds
node tests/webhook-route.test.mjs  # 19  the route itself, real Ed25519 with a test key
node tests/org-cache.test.mjs      # 9   which organisation, with no signal
node tests/sync_and_webhook_mutants.mjs  # 20 of 20 mutants (2026-12-24)
node tests/offline-drain.e2e.mjs   # 9   capture offline, reconnect, queue empties
python tests/postgis.test.py        # 25  real migrations on real Postgres
python tests/farm_lists.test.py     # 61  farm-list intake on real PostGIS
python tests/ghl_lead_followup.test.py  # 53  saved sandbox runs plus doctored copies that must fail

(cd edge && npm install && npm run test:all)   # 43 + 28 mutants + 14 in real workerd
(cd outbound && python -m pytest -q && python tests/mutants.py)   # 1,141 tests, 210 of 210 mutants (2026-12-23)
(cd leaddesk && python -m pytest -q && python mutants.py)   # 110 tests on Postgres 17, 42 of 42 mutants (2026-12-23); needs DATABASE_URL_TEST
python tests/verify_public_keys.py  #     shipped keys == HighLevel's published keys
python tests/tenant_isolation.py    #     live GHL cross-tenant isolation, with a control
python tests/verify_oauth_claims.py # 17  decodes the JWTs, re-runs isolation
node tests/hosted-supabase.e2e.mjs # 10  the SHIPPING transport vs hosted Supabase
```

Which suites skip on a fresh clone, what each needs, and the mistakes behind specific tests are in [docs/test-notes.md](docs/test-notes.md).

The counts above are what each suite prints. On 2026-10-07 I re-ran nine of them from a fresh clone and all passed with the printed counts. No log was kept, so treat that as a recollection. The rest need the gitignored token files and the hosted Supabase project.

**A green test proves nothing until it has been watched go red for the right reason.**
Reverting the coordinate order in `0002_postgis.sql` produced 5 failures. They included the 40 km property collapsing to 4.75 km (checked once, not a saved mutant).


---

## Running it

```bash
npm install
cp .env.example .env.local          # then fill in

# Supabase, or Postgres 17 with PostGIS plus tests/supabase_shim.sql (auth.uid()); apply 0001 to 0006 in order (`npx supabase start` does it for a local stack)
psql "$SUPABASE_DB_URL" -f supabase/migrations/0001_schema.sql
psql "$SUPABASE_DB_URL" -f supabase/migrations/0002_postgis.sql
psql "$SUPABASE_DB_URL" -f supabase/migrations/0003_field_captures.sql   # then 0004_storage_field_photos.sql (needs Supabase's storage schema), 0005_farm_lists.sql and 0006_pull_sync.sql

npm run build
DEMO_SINK=1 npm start               # http://localhost:3000/capture
```

Required env: `NEXT_PUBLIC_SUPABASE_URL`, `NEXT_PUBLIC_SUPABASE_ANON_KEY`, `SUPABASE_SERVICE_ROLE_KEY` and `NWS_USER_AGENT` (NWS returns **403** on an empty User-Agent, measured).

`DEMO_SINK=1` enables `/api/demo/queue`, a local no-op sink so the queue can drain without Supabase credentials. It refuses to run in production unless explicitly set, so it cannot become an open upload endpoint. With Supabase configured, swap the capture page's transport for `createSupabaseOutboxTransport`.

### Local Postgres for the PostGIS suite

```bash
docker run --rm -d --name pgis -e POSTGRES_PASSWORD=pw -p 55432:5432 postgis/postgis:17-3.5
python tests/postgis.test.py
```

`tests/supabase_shim.sql` stands in for the `auth` schema and Supabase's default privileges, so RLS can be **exercised** locally. It validates policy logic, not Supabase's permission model.

### The shim is no longer the last word

Why the PostGIS suite ran on a shim first, and what replaced it: [docs/SUPABASE_SHIM.md](docs/SUPABASE_SHIM.md).

---

## Farm lists

`supabase/migrations/0005_farm_lists.sql` validates a customer's GeoJSON of GPS points and polygons. Each plot gets a status and a reason code. `plot_overlaps` reports hectares and percent of overlap with a reference layer on geography. A bow-tie ring is rejected, not repaired. Two squares that only share an edge are not an overlap. Measured on 2026-10-24: 61 checks on real PostGIS and 17 of 17 guards caught by the mutation check. Sample data only, nothing deployed. The decisions, reason codes and limits are in [docs/farm-lists.md](docs/farm-lists.md).

## Scope and next steps

- **Runs locally.** The Next.js app runs on a local machine.
- **iOS is documentation, not measurement.** The browser suite is Chromium on Windows. It proves the adapter is correct against the standard APIs. The seven-day eviction and the smaller iOS quota are cited from WebKit's own docs. They have not been reproduced on a device here. Android was run on an emulator, not a physical phone.
- **Webhook subscription registration is UI-only** on both paths, by the vendor's design. Both paths are handled in code. Neither can be created by API.
- **No live authenticated write to a customer's production account.** The sandbox work is real. A production write is not claimed.
- **The workflow path is unsigned** and cannot be made otherwise. Prefer Marketplace app
  webhooks, which are free, signed, retried and logged.
- **Roof geometry is not solved here.** Ridge, hip and valley measurement has no free and legal source.
- **Google imagery is off-limits** for this shape of product. Its terms forbid tracing or digitising building outlines, training models on it, and mixing it with a non-Google basemap.

---

## Free vs paid, and why it matters for reuse

What is free and permanent and what expires or costs money: [docs/FREE_VS_PAID.md](docs/FREE_VS_PAID.md).

