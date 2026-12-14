# Hunter: where each fixture comes from

Retrieved 2026-12-15 with `webread.cjs` from https://hunter.io/api-documentation/v2 , section Enrichment (Email Enrichment, Company Enrichment). Nothing here is a real Hunter answer: no fixture is `observed`, and no Hunter account was used.

Provenance tags: `doc` means copied or derived from the vendor page. `ASSUMED` means the page does not state it, and the tests and the stand-in server say what would settle it.

| Fixture | Provenance | Source | What it holds |
|---|---|---|---|
| `person_find.doc.json` | doc | https://hunter.io/api-documentation/v2 , Email Enrichment, "Response: 200 OK" | The page's example answer for `GET /v2/people/find?email=matt@hunter.io`, cut down to the fields the client reads (name, employment, geo) and a few identifying ones. |
| `company_find.doc.json` | doc | https://hunter.io/api-documentation/v2 , Company Enrichment, "Response: 200 OK" | The page's example answer for `GET /v2/companies/find?domain=hunter.io`, cut down to name, category, geo and `metrics.employees`. |

## What the page states and the stand-in follows

- The key goes in the `X-API-KEY` header (the page's curl examples). A missing or wrong key is refused by the stand-in with 401, which is ASSUMED: the page prints no body for it.
- A 404 means nothing is known about the email or the domain.
- A 451 with the error `claimed_email` means the person asked Hunter to stop processing their personal data, and the page says not to process the address yourself in any way. The client maps it to `claimed` and the command drops the row and suppresses the address. The body layout of the 451 answer is ASSUMED (an `errors` list); the client reads only the status code.
- Both endpoints are limited to 15 requests a second and 500 requests a minute. The page does not print the 429 answer, so the stand-in's 429 and the client's wait on it are ASSUMED (the same generic retry loop as the other vendors).

## Not on the page

- The plan or credit cost of a call. The page for these two endpoints was not read for pricing, so the client has no credits call and does not claim a cost per lookup.
- The exact set of values of `employment.seniority` and `metrics.employees`. The command copies the text it receives and never maps it.