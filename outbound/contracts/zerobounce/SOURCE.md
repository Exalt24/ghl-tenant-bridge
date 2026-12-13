# ZeroBounce: where each fixture comes from

Retrieved 2026-12-13 with `webread.cjs` from the ZeroBounce documentation pages listed below. Nothing here is a real ZeroBounce answer: no fixture is `observed`, and no ZeroBounce account was used.

Provenance tags: `doc` means copied or derived from the vendor page. `ASSUMED` means the page does not state it.

| Fixture | Provenance | Source URL | What it holds |
|---|---|---|---|
| `validate.doc.json` | doc for the property names, ASSUMED for the values | https://www.zerobounce.net/docs/email-validation-api-quickstart/v2-validate-emails | The page's "JSON Properties" table gives each property and its meaning; the values are made up from those meanings and the page's example address `valid@example.com`. `mx_found` is the string `"true"` because the page says "Returned as a string". |
| `credits.doc.json` | doc | https://www.zerobounce.net/docs/email-validation-api-quickstart/v2-credit-balance-response | The page's successful response. |
| `credits_error.doc.json` | doc | https://www.zerobounce.net/docs/email-validation-api-quickstart/v2-credit-balance-response | The page's error response, `Credits` -1. |
| `status_codes.doc.json` | doc | https://www.zerobounce.net/docs/email-validation-api-quickstart/v2-status-codes | Every status and sub status row with the page's "What to do" column, and the verdict the client must give it. A test runs every row through the client's mapping. |

Other pages read: https://www.zerobounce.net/docs/email-validation-api-quickstart/ (the Postman collection with the base URL `https://api.zerobounce.net/v2`, regional hosts and the bulk host), https://www.zerobounce.net/docs/frequently-asked-questions/email-warmup (a volume rule of about 0.1 percent of a typical daily send, no ramp table).

## What the page states about limits

- `/v2/validate` allows 80,000 requests in 10 seconds (100,000 for ZeroBounce ONE customers); "Exceeding this limit will result in a temporary block for 1 minute". Bad API key requests (200 in an hour) block the key for an hour.
- Unknown results never use a credit.
- The page does not print the HTTP code of a block, so the stand-in answers 429 with no `Retry-After` and the client waits the documented 60 seconds. That code is ASSUMED.

## Not on the page

- The body of an error from `/v2/validate` (a bad key, no credits). The client reads an `error` field when there is one and treats it as an error; that field is ASSUMED.
- Batch validation and the bulk file API are not built.
- ZeroBounce's own terms say the API "may not be used externally within a third party product, platform, or service" without approval. This package is for one team's own lists and builds no reseller path.
