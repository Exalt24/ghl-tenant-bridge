# HighLevel contacts and opportunities: where each fixture comes from

Retrieved 2026-12-13 with `webread.cjs` from the HighLevel marketplace documentation. Nothing here is a real HighLevel answer: no fixture is `observed`, and no HighLevel account or token was used for this package. (The repository's `docs/INTEGRATION_CONTRACT.md` records separate measurements against a HighLevel sandbox; none of those was repeated for these two calls.)

Provenance tags: `doc` means copied or derived from the vendor page. `ASSUMED` means the page does not state it.

Both calls go to `https://services.leadconnectorhq.com` with `Authorization: Bearer <token>` and `Version: v3` ("API Version. Send v3." on both pages).

| Fixture | Provenance | Source URL | What it holds |
|---|---|---|---|
| `upsert_response.doc.json` | doc | https://marketplace.gohighlevel.com/docs/ghl/contacts/upsert-contact | The page's 201 example for `POST /contacts/upsert`: `new`, `contact.id`, `traceId`. The page says upsert answers 201 whether it created or matched, and `new` tells which. Request: `locationId` is required; `email`, `phone`, `source` and the rest are optional. |
| `opportunity_created.doc.json` | doc | https://marketplace.gohighlevel.com/docs/ghl/opportunities/create-opportunity | The page's 201 example for `POST /opportunities/`: an `opportunity` object with `id`. Request: `pipelineId`, `locationId`, `name` (255 characters at most) and `status` (open, won, lost, abandoned) are required; `pipelineStageId` and `contactId` are optional. |
| `opportunity_duplicate.assumed.json` | ASSUMED for the layout | the same page, its description paragraph | The page says a second opportunity for the same contact in the same pipeline "returns 400 with code: OPPORTUNITY_NO_DUPLICATE and the existing opportunity id in meta.existingId". The page prints no body, so a top level `code` and `meta.existingId` is ASSUMED, and `message` is made up. |

## Two sentences from the upsert page that change the code

- "When Upsert updates an existing contact, this list [`tags`] replaces all of the contact's tags." So the client never sends `tags`.
- "Idempotency-Key is not supported. Upsert matches an existing contact by email or phone ... so for requests that include an email or phone it is safer to retry than Create Contact." So the client retries an upsert and does not use Create Contact.

## Not covered

Adding a tag (`POST /contacts/{contactId}/tags`) and a pipeline or stage lookup are not built: the pipeline and stage ids come from environment variables named in the config. The `Allow Duplicate Contact` and `allowDuplicateOpportunity` location settings change what these calls do and were not read from any account.
