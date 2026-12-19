# Smartlead API: where each fixture comes from

Retrieved 2026-12-19 with `webread.cjs` from the Smartlead API documentation (https://api.smartlead.ai/introduction) and its OpenAPI file (https://api.smartlead.ai/openapi/core.json). Nothing here is a real Smartlead answer: no fixture is `observed`. A free trial sign-up was tried on 2026-12-19 and stopped at a Cloudflare "Verify you are human" box on https://app.smartlead.ai/sign-up/, so no Smartlead account or API key exists (the page is saved in `docs/evidence/`).

Provenance tags: `doc` means copied or derived from the vendor page or its OpenAPI examples. `ASSUMED` means the page does not state it.

Base URL https://server.smartlead.ai/api/v1. Authentication is an `X-API-Key` header, an `Authorization: Bearer <key>` header or an `api_key` query parameter (https://api.smartlead.ai/authentication); this client sends the bearer header so the redaction layer masks it. Limits (200 requests a minute for an account key, 60 for a client key, endpoint limits on top, `X-RateLimit-*` headers, a 429 with `Retry-After`) are on https://api.smartlead.ai/guides/rate-limits and https://api.smartlead.ai/guides/error-handling, which also describe the `X-Smartlead-Idempotency-Key` header on every POST (a replay inside 24 hours returns the first answer with `X-Smartlead-Idempotent-Replayed: true`, a 409 means the first call is still running, and a 5xx, 401, 402, 403, 408, 409, 425 or 429 stores no key).

| Fixture | Provenance | Source URL | What it holds |
|---|---|---|---|
| `campaign_created.doc.json` | doc | https://api.smartlead.ai/api-reference/campaigns/create | The response of `POST /campaigns/create` (body `name` and optional `client_id`): `ok`, `id` (a number), `name`, `created_at`. The campaign is created as a draft. |
| `sequences_saved.doc.json` | doc | https://api.smartlead.ai/api-reference/campaigns/update-sequences | The response of `POST /campaigns/{id}/sequences`. The request page gives `sequences[]` with `seq_number`, `seq_delay_details.delay_in_days` (required; `delay_in_hours` is rejected), `subject`, `email_body`, `seq_type`. |
| `email_accounts.doc.json` | doc | https://api.smartlead.ai/api-reference/email-accounts/get-all | One account built from the OpenAPI example of `GET /email-accounts` (paging with `offset` and `limit` of 1 to 500). Secret columns are left out. `warmup_details.status` is ASSUMED to be the warmup state word, the example shows a `warmup_details` object. |
| `leads_add_response.doc.json` | doc | https://api.smartlead.ai/api-reference/campaigns/add-leads | The counts of `POST /campaigns/{id}/leads`: `upload_count`, `total_leads`, `already_added_to_campaign`, `duplicate_count`, `invalid_email_count`, `block_count`, `bounce_count`, `skipped_in_other_campaign_count`, `is_lead_limit_exhausted`. The request holds up to 1000 leads in `lead_list`, `settings` flags to ignore the block list, unsubscribe list and other campaigns, and `additionalProperties: false`. The page says an answer can be 200 with `ok: false`. |
| `campaign_analytics.doc.json` | doc | https://api.smartlead.ai/api-reference/campaigns/get-analytics | The OpenAPI example of `GET /campaigns/{id}/analytics`. The counts are strings, `status` is a word and `campaign_lead_stats` is an object of numbers. |
| `error_429.doc.json` | doc | https://api.smartlead.ai/guides/rate-limits | The 429 body used since 1 December 2026: `error.code` RATE_LIMITED, `scope` account or endpoint, `retry_after_seconds`. |
| `webhook_email_reply.doc.json` | doc | https://api.smartlead.ai/api-reference/webhooks/events | The EMAIL_REPLY payload: `from_email`, `subject`, `reply_body`, `campaign_id`, `stats_id`, `sl_email_lead_id`, `reply_message` with `message_id` and `text`. Values are made up; the field names are the page's. |
| `webhook_lead_unsubscribed.doc.json` | doc | https://api.smartlead.ai/api-reference/webhooks/events | The LEAD_UNSUBSCRIBED payload: `lead_email`, `lead_name`, `campaign_name`, `campaign_id`. |

Webhook creation (`POST /campaigns/{id}/webhooks` with `name`, `webhook_url` and `event_types`, https://api.smartlead.ai/api-reference/campaigns/save-webhooks) lists these events: EMAIL_SENT, FIRST_EMAIL_SENT, EMAIL_OPEN, EMAIL_LINK_CLICK, EMAIL_REPLY, LEAD_UNSUBSCRIBED, LEAD_CATEGORY_UPDATED, EMAIL_ACCOUNT_DISCONNECTED, LINKEDIN_DISCONNECTED, EMAIL_BOUNCE, CAMPAIGN_STATUS_CHANGED, UNTRACKED_REPLIES, MANUAL_STEP_REACHED, MANUAL_REPLY_SENT. Signing follows the Standard Webhooks scheme (https://api.smartlead.ai/api-reference/webhooks/signing-secret and https://api.smartlead.ai/guides/webhook-integration): headers `webhook-id`, `webhook-timestamp` (unix seconds) and `webhook-signature` (`v1,` and a base64 HMAC-SHA256 over `id.timestamp.body`), keyed by the bytes after `whsec_` decoded from base64.

The status endpoint (`POST /campaigns/{id}/status` with `START`, `PAUSED` or `STOPPED`, https://api.smartlead.ai/api-reference/campaigns/update-status) answers 400 for a start with no schedule. The create page's prose says PATCH for schedule and status while the index and the OpenAPI file say POST; this client follows the OpenAPI file.

## Not on the pages

- Whether a reply payload carries an auto-reply flag. It does not, so every Smartlead reply is read as a person's and triage still looks at the words.
- The body of a 401 other than its `message` text. This client reads only the status.
- Creating or rotating a webhook signing secret is not built; the receiver takes the secret from an environment variable.
- Sequence variants, schedules, client keys, lead categories and the inbox (master inbox) endpoints are not built.
- The vendor also runs a hosted MCP server (https://api.smartlead.ai/mcp/overview). It is not used here.
