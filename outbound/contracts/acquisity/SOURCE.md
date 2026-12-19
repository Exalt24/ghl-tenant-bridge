# Acquisity API: where each fixture comes from

Retrieved 2026-12-19 with `webread.cjs` from the Acquisity developer documentation (https://developer.acquisity.ai), the OpenAPI file at https://api.acquisity.ai/openapi.json and the agent page https://www.acquisity.ai/developers.md. No fixture is `observed`. A free Acquisity account and a workspace key were made on 2026-12-19 and a few read calls and draft campaign requests were sent to the real service, by hand and through this client (the record is `docs/evidence/acquisity-real-calls-2026-12-19.md`); those answers were used to check the shape of the operation envelope and are not stored as fixtures, except that `operation_failed.assumed.json` carries the one error message that run returned.

Provenance tags: `doc` means copied or derived from the vendor page or its OpenAPI file. `ASSUMED` means the page does not state it.

Base URL https://api.acquisity.ai/v1, `Authorization: Bearer <key>` with a workspace key (`acq_org_...`) or a personal token (`acq_live_...`), from https://developer.acquisity.ai/authentication. Limits (600 calls in 10 minutes for a token, 3,000 for a person, `RateLimit-*` headers, a 429 with `Retry-After`) are on https://developer.acquisity.ai/rate-limits. Scopes are on https://developer.acquisity.ai/scopes. The error envelope and codes are on https://developer.acquisity.ai/guides/errors. Slow writes answer 202 with a `Location` header for `/v1/operations/{id}` (https://www.acquisity.ai/developers.md); the OpenAPI file gives the operation statuses `queued`, `running`, `succeeded`, `failed`, `cancelled` and `needs_attention`. The polling rhythm used here (1, 2, 4 seconds, capped at 30, honouring `Retry-After`) is the rhythm the Acquisity help pages describe for background work; this client's cap of attempts is its own.

| Fixture | Provenance | Source URL | What it holds |
|---|---|---|---|
| `operation_queued.doc.json` | doc | https://api.acquisity.ai/openapi.json | The 202 body of a queued operation: `id`, `status`, `links.self`. |
| `operation_succeeded.assumed.json` | ASSUMED | https://api.acquisity.ai/openapi.json | The operation envelope (`id`, `action`, `status`, `result`, `error`, timestamps) is the OpenAPI schema. The content of `result` for `campaign.create` (an `id` and a `status`) is ASSUMED: no draft campaign could be created on the free plan, so that answer was never seen. The client accepts `result.id`, `result.campaignId` or `result.campaign.id`. |
| `operation_failed.assumed.json` | ASSUMED | https://api.acquisity.ai/openapi.json | A failed operation: `error.code` `failed_precondition`, `retryable` false. The error text is the one the real service returned on 2026-12-19 to a workspace with no sending set up. |
| `campaign_metrics.doc.json` | doc | https://api.acquisity.ai/openapi.json | `GET /workspaces/{id}/campaigns/{id}/metrics`: `data.metrics` with `emailsSentCount`, `replyCount`, `uniqueReplyCount`, `bouncedCount`, `openRate`, `replyRate`, `bounceRate`, `totalMeetingBooked`, and `data.steps`. The numbers are made up. |
| `campaign_validate.doc.json` | doc | https://api.acquisity.ai/openapi.json | `GET .../campaigns/{id}/validate`: `data.ready` and `data.failures[]` with `rule` (`leads_missing`, `sequence_missing`, `sending_accounts_missing`) and `message`. |
| `error_429.doc.json` | doc | https://developer.acquisity.ai/rate-limits | The 429 envelope: `error.code` `rate_limited`, `message`, `requestId`. |
| `webhook_reply.doc.json` | doc | https://developer.acquisity.ai/guides/webhooks | The `inbox.reply.received` event: `id`, `event`, `createdAt`, `test`, and `data` with `threadId`, `messageId`, `campaign`, `lead` (`email`, `name`, `company`), `subject`, `text`, `isAutoReply`, `isOutOfOffice`, `isDnc`. Values are made up. |
| `webhook_verification.doc.json` | doc | https://developer.acquisity.ai/guides/webhooks | The signed `endpoint.verification` event with a one-time `data.challenge` the receiver must echo as `{"challenge": "<same>"}` with a 2xx status. |

Signature header: `X-Acquisity-Signature: t=<unix>,v1=<hmac_sha256(t.body)>` over the original raw bytes, a timestamp older than five minutes is rejected, and the body `id` (also sent as `Idempotency-Key`) is the key to deduplicate on (https://developer.acquisity.ai/guides/webhooks). That the HMAC key is the signing secret string as shown, and that the digest is written in hex, are ASSUMED: the page gives the format and not those two details.

Campaign calls used: `POST /workspaces/{id}/campaigns` (`name`, makes a draft), `POST .../campaigns/{id}/sequence` (`steps` of `delayInDays` and `variants` of `subject` and `body`, or `niche`, exactly one of the two), `POST .../campaigns/{id}/leads` (1 to 1,000 `leads`, an `Idempotency-Key` header is required), `GET .../campaigns/{id}/validate`, `GET .../campaigns/{id}/metrics`, `GET .../sending-accounts`, `POST .../webhooks` (`url` and `events`; the signing `secret` is shown once). All are in the OpenAPI file.

## Not on the pages

- The shape of the `result` of a finished add-leads operation. The client reads only its `status` and `result.dispatchStatus`, and a `timed_out` dispatch is recorded and never resent, because the guide says it may still finish.
- The key bytes of the webhook HMAC (see above).
- Launching a campaign sends real email. The client has no launch call on purpose; it has pause.
- The vendor also runs an MCP server (https://www.acquisity.ai/developers.md lists 459 tools). It is not used here.
