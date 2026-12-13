# Instantly API v2: where each fixture comes from

Retrieved 2026-12-13 with `webread.cjs` from the Instantly developer documentation (its pages end in `.md` and carry the OpenAPI for the endpoint). Nothing here is a real Instantly answer: no fixture is `observed`, and no Instantly account or API key was used.

Provenance tags: `doc` means copied or derived from the vendor page. `ASSUMED` means the page does not state it.

Base URL https://api.instantly.ai/api/v2 and `Authorization: Bearer <key>` come from https://developer.instantly.ai/ and https://developer.instantly.ai/getting-started/authorization. The workspace limit (100 requests a second, 6,000 a minute, a 429 over it) is on https://developer.instantly.ai/getting-started/rate-limit, which also advises batches and a wait between them.

| Fixture | Provenance | Source URL | What it holds |
|---|---|---|---|
| `leads_add_response.doc.json` | doc | https://developer.instantly.ai/api-reference/lead/add-leads-in-bulk-to-a-campaign-or-list.md | The response schema's examples for `POST /api/v2/leads/add`: `status`, `total_sent`, `leads_uploaded`, `in_blocklist`, `duplicated_leads`, `skipped_count`, `invalid_email_count`, `incomplete_count`, `duplicate_email_count`, `remaining_in_plan`, `created_leads`. The same page gives the request: up to 1000 leads, `campaign_id` or `list_id` but not both, an optional `idempotency_key` (a key is permanent, so one per batch), and the lead properties with `additionalProperties: false`. |
| `campaigns_analytics.doc.json` | doc | https://developer.instantly.ai/api-reference/campaign/get-campaigns-analytics.md | One object built from the schema's examples for `GET /api/v2/campaigns/analytics` (a list of them is the answer). The page also gives the `campaign_status` meanings (0 Draft, 1 Active, 2 Paused, 3 Completed, 4 Running Subsequences, -99 Account Suspended, -1 Accounts Unhealthy, -2 Bounce Protect) and the query parameters `id`, `ids` (repeated), `start_date`, `end_date`, `exclude_total_leads_count`. |
| `emails_list.doc.json` | doc | https://developer.instantly.ai/api-reference/email/list-email.md | One item built from the Email schema's examples for `GET /api/v2/emails` (the Unibox), with `next_starting_after`. The page says the endpoint is limited to 20 requests a minute and gives `email_type=received`, `campaign_id`, `min_timestamp_created`, `starting_after` and `limit` (1 to 100). `ue_type` 2 is "Received". |
| `lead_labels.doc.json` | doc | https://developer.instantly.ai/api-reference/leadlabel/list-lead-label.md | One label built from the Lead Label schema's examples for `GET /api/v2/lead-labels`: `label`, `interest_status_label` (positive, negative, neutral), `interest_status`. |
| `lead_list_created.doc.json` | doc | https://developer.instantly.ai/api-reference/leadlist/create-lead-list.md | The Lead List schema's examples for `POST /api/v2/lead-lists` (body: `name`, optional `owned_by` and `has_enrichment_task`). |
| `error_429.doc.json` | doc | the 429 response of https://developer.instantly.ai/api-reference/lead/add-leads-in-bulk-to-a-campaign-or-list.md | `statusCode`, `error`, `message` for a rate limit. |

The lead interest values (1 Interested, 2 Meeting Booked, 3 Meeting Completed, 4 Won, 0 Out of Office, -1 Not Interested, -2 Wrong Person, -3 Lost, -4 No Show) are the `lt_interest_status` enum on the bulk add page. The Unibox item carries `i_status`; the page says only "the interest status of the email", so reading it with the same meanings is ASSUMED.

## Not on the pages

- A `Retry-After` header on a 429 other than the emails page's bulk read limit ("A bulk read limit returns 429 with Retry-After in seconds"). Without one, the client waits a capped doubling backoff.
- A field that counts booked meetings. The analytics answer has `total_opportunities` and no meeting count, so the weekly report uses opportunities as its booked proxy and says so.
- Campaign creation, sequences and the email account (inbox) endpoints are not built.
