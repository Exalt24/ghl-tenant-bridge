# Base44 quote form to HighLevel

A visitor fills in a quote request on a Base44 app. A few seconds later the request is a contact, a note and an open opportunity in a HighLevel sub-account. This page is how that was built and read back on 2026-12-15, with the limits that showed up on the way.

Everything ran against the free HighLevel developer sandbox (sub-account `ASC Test Tenant B`) and a Base44 app on the free plan, the getaway calculator for a sample resort described in [wordpress-elementor-lab](https://github.com/Exalt24/wordpress-elementor-lab/blob/main/docs/base44-calculator.md). Every contact is invented and the app says it creates no booking.

![The quote form on the published Base44 app](screenshots/base44-quote/run2-2-form.png)

*The form as a visitor sees it on https://cove-stay-calc.base44.app. Room, nights, guests and the total come from the calculator and are read only.*

## The route

```
Base44 quote form --> Base44 backend function submitQuoteToCrm --> HighLevel API v2
                        (secrets in the app: token, location, pipeline, stage)
                          1. POST /contacts/upsert           tag base44-quote, source "Base44 Cove Harbor calculator"
                          2. POST /contacts/{id}/notes       room, nights, guests, total, the visitor's note
                          3. POST /opportunities/            pipeline Lead follow-up, stage New enquiry, value = the total
```

The browser never talks to HighLevel. It calls the backend function, and the function reads four Base44 app secrets (`GHL_TOKEN`, `GHL_LOCATION_ID`, `GHL_PIPELINE_ID`, `GHL_STAGE_ID`) and makes the three calls in order. The function validates the name and email again on the server.

The token is a HighLevel private integration made for this form: sub-account level, four scopes only (`contacts.readonly`, `contacts.write`, `opportunities.readonly`, `opportunities.write`). Its scope limit was checked: the same token gets 200 on contacts and pipelines and 401 `The token is not authorized for this scope.` on workflows. It sits in the Base44 secret and in an untracked file on this machine, never in this repo. A scan of the five scripts the published page loads (749 KB) found neither the token, the HighLevel host nor the location id; only the function name.

## What was run

Three submissions through the published page in a headless Chromium (`tests/base44_submit_quote.cjs`), each followed by a read-back through the HighLevel API (`tests/base44_quote_readback.py`, saved runs in `docs/test-runs/base44-quote-2026-12-15-run1.json` to `run3.json`).

| Run | Room, nights, guests | Total the page showed | Contact | Note | Opportunity |
|---|---|---|---|---|---|
| 1 | Lagoon Villa, 4, 6 | 2,403.52 | found by email, tag and source right | 1 note with all four facts | 1 in the quote pipeline, value 2,403.52 |
| 2 | Palm Cove Studio, 3, 2 | 853.44 | same | same | 1, value 853.44 |
| 3 | Reef Suite, 2, 3, no phone given | 860.16 | same | same | 1, value 860.16 |

All three read-backs passed. A fourth submission with the email `not-an-email` showed "That email address doesn't look right." on the form and created nothing (the duplicate lookup for it returned no contact; the tagged contact count stayed at 3).

![The opportunities board in HighLevel](screenshots/base44-quote/highlevel-pipeline.png)

*The Lead follow-up pipeline, stage New enquiry: the three quote opportunities with the totals the visitor saw.*

![The contact in HighLevel](screenshots/base44-quote/highlevel-contact.png)

*A contact from run 2. It says Created by: INTEGRATION, carries the tag and has the opportunity in its activity.*

`tests/base44_quote_readback.test.py` checks the read-back itself offline: 15 checks, a good record first and then doctored copies (no tag, wrong source, wrong value, wrong status, a second opportunity, a record from another pipeline), each refused for the right reason.

## The limits that were real

- **Base44 free plan: the code is read only.** The editor says "Code editing is only available on paid plans." The function and the form were built by a prompt to the Base44 builder, and changes go through more prompts. There is no code export to a repository on this plan either, so the function source is not in this repo.
- **Backend functions and secrets were available on the free plan,** and the function ran in production after one Publish. Publishing took a few minutes, and the live page did not show the form until it finished (a page reload during that wait cancelled the first attempt).
- **The HighLevel API answers a browser preflight** (`Access-Control-Allow-Origin: *`, measured with an OPTIONS request from the app's origin), so CORS was not the obstacle. Calling it from the page would still put the token in the browser, which is why the call is made from the backend function.
- **HighLevel's Inbound Webhook trigger was not used.** The earlier sandbox work in [DEMO_PORTABILITY.md](DEMO_PORTABILITY.md) found it is a premium trigger billed per execution, so the route calls the API with a scoped token instead. That is a choice made from those notes, not a test of the trigger in this run.
- **The contact upsert matches on phone as well as email.** Run 1 used a phone number that an older test contact from 2026-11-09 already had, so the upsert updated that contact (name, email, tag) instead of making a new one. The read-back passed because it counts only opportunities in the quote pipeline; the older opportunity on the same contact is in another pipeline. Runs 2 and 3 used fresh numbers and made new contacts.
- **The contact search index lags a write.** The read-back asks the duplicate lookup, which answers at once, and retries for up to 90 seconds.

## Not done

- The Base44 app was not given a custom domain or a removed badge (paid features), so the free-plan badge is still on the page.
- No real visitor, no real resort and no production HighLevel account were involved.
- One page, one pipeline, no retry or queue between the function and HighLevel, and the function keeps no copy of its own. A second quote from the same email used to show HighLevel's duplicate-opportunity error on the form. On 2026-12-27 a builder prompt changed the function to update that guest's card instead: two quotes from one invented guest left one card at the newer total with both notes, read back through the API. Any other HighLevel failure is meant to show a plain retry message, and that branch has not been provoked, so it is untested.
