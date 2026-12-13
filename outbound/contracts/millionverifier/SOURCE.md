# MillionVerifier: where each fixture comes from

Retrieved 2026-12-13 with `webread.cjs` from https://developer.millionverifier.com/ (the page is a single ReDoc document, API version 3.1.0). Nothing here is a real MillionVerifier answer: no fixture is `observed`, and no MillionVerifier account was used.

Provenance tags: `doc` means copied or derived from the vendor page. `ASSUMED` means the page does not state it, and the tests and the stand-in server say what would settle it.

| Fixture | Provenance | Source | What it holds |
|---|---|---|---|
| `single_response.doc.json` | doc | https://developer.millionverifier.com/ , "Verify an email address in real time", response sample `SingleApiResponse` | The page's example answer, as printed. |
| `credits.doc.json` | doc | https://developer.millionverifier.com/ , "API credits", response sample | The page's credits answer. |
| `error_invalid_key.doc.json` | doc for the body, ASSUMED for the single endpoint | https://developer.millionverifier.com/ , "Download report", response sample `Invalid_API_key` | The error body the page prints for the bulk download. The single endpoint's demo keys (`API_KEY_FOR_ERROR_INVALID_APIKEY`, `..._INSUFFICIENT_CREDITS`, `..._NO_APIKEY` and others) say these errors exist but the page prints no body for them, so the same `error` field is assumed. |

## Result words

The page names the single answer's `result` field but no list of its values. The client maps `ok`, `catch_all`, `unknown`, `invalid` and `disposable`, which are the bulk API's status filter values (`filter=ok_and_catch_all`, `statuses=ok,catch_all,unknown,invalid,disposable`) and the names of the demo keys (`API_KEY_FOR_OK`, `..._CATCH_ALL`, `..._INVALID`, `..._UNKOWN`, `..._DISPOSABLE`). Those words in the single answer are ASSUMED. A word that is not in the table maps to `unknown` with `mapped` false.

## Not on the page

- A rate limit. The page states none, so the stand-in's 429 and the client's wait on it are ASSUMED (a generic rule, not a MillionVerifier fact).
- The wording of every error other than `invalid_api_key`.
- The bulk API is not built: the page says larger lists go there, and this package caps a single call run (`single_call_cap`, 200 by default).
