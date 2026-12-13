# NeverBounce: where each fixture comes from

Retrieved 2026-12-13 with `webread.cjs` from the NeverBounce developer pages listed below. Nothing here is a real NeverBounce answer: no fixture is `observed`, and no NeverBounce account was used.

Provenance tags: `doc` means copied or derived from the vendor page. `ASSUMED` means the page does not state it.

| Fixture | Provenance | Source URL | What it holds |
|---|---|---|---|
| `error_missing_key.doc.json` | doc | https://developers.neverbounce.com/reference/error-handling , "Example Error Response" | The page's example, as printed. An error comes back with a 2xx code and a `status` word. |
| `single_check.doc.json` | doc for the property names and the values, ASSUMED for the layout | https://developers.neverbounce.com/reference/single-check | The page lists the `result` codes (`valid`, `invalid`, `disposable`, `catchall`, `unknown`), the `flags` and `suggested_correction`, and `execution_time` appears in the error example. The page's response example is an interactive widget that was not saved, so a flat object with those five properties is ASSUMED, and so is the flag array holding strings. |

Other pages read: https://developers.neverbounce.com/reference/usage-guidelines (single checks are for a form or a button, not for working through a list: "Your account may be locked and API access disabled"; bulk jobs are limited to 10 concurrent and 50 runs a day), https://developers.neverbounce.com/reference/authentication, https://developers.neverbounce.com/reference/account-info.

## The error words

`general_failure`, `auth_failure`, `temp_unavail`, `throttle_triggered` and `bad_referrer` are the page's table. The client maps `auth_failure` to an auth error, `throttle_triggered` to a rate limit it waits out, `temp_unavail` to a server error it retries and the other two to a bad request.

## Not on the page

- The account info answer. The saved page shows the path and the key parameter and no body, so no credit call is built.
- The rate limit numbers. The page names the `throttle_triggered` status and says to try again shortly, with no figure.
- The Jobs API for bulk lists is not built.
