# Follow Up Boss setup kit

A plan file for a realtor's follow up, loaded into Follow Up Boss through its official API, with an open house sign-in page that starts a follow up only for people who asked for one.

Sign-in page (made-up listing, takes made-up contacts only): https://openhouse-signin.dcruz-666.workers.dev/signin?listing=12-sample-street

<img src="qr/12-sample-street.png" width="160" alt="QR code for the sample listing's sign-in page">

## What is in the folder

| File | What it does |
|---|---|
| `plan.json` | The whole setup in one place: 14 email and 5 text templates, 6 follow up sequences with day offsets and channel, tags, consent basis, listings and the sender's details. Sample content. |
| `fubkit.py` | Checks the plan, creates or updates the templates, puts made-up leads through every sequence, reads them back and prints PASS or FAIL. Writes nothing without `--write`. |
| `worker.mjs` | A Cloudflare Worker with the sign-in and unsubscribe pages. |
| `BUILD_SHEET.md` | Generated from the plan: the clicks only an account owner or admin can do (action plans, automations, Lead Flow), and the voicemail and video email setup. |
| `openhouse.py` | The same sign-in served from your own machine, for a run with no Cloudflare account. It applies one plan per listing from `listings.example.json`. |

## Run it

```bash
python fubkit.py check                  # no account needed
export FUB_API_KEY=...                  # Admin > API in Follow Up Boss
python fubkit.py apply                  # dry run; add --write to create and update
python fubkit.py test --write --stand-in --worker-url https://your-worker.workers.dev
python fubkit.py retire --write         # move the made-up leads to the Trash stage
python fubkit.py sheet                  # rebuild BUILD_SHEET.md after editing the plan
python fubkit.py qr                     # one QR code per listing (pip install segno==1.6.6)

npx wrangler deploy                     # set site_url in plan.json to your own address first
npx wrangler secret put FUB_API_KEY
```

`--stand-in` is for an account where the action plans are not built yet: the API cannot create them, so the test uses one of Follow Up Boss's ready made plans and says so on each line.

## What the rules are

- A follow up starts only for a ticked box, on a box for email and text and a separate one for voicemail. The wording version, time and choices are written on the person's timeline.
- Implied consent has an end. `check` refuses a sequence that still sends after 6 months from an inquiry or 2 years from a purchase.
- Every template carries the sender's name, mailing address, contact details and an unsubscribe link.
- Unsubscribing tags the person, records consent as withdrawn and pauses their running plans. Signing in again does not restart them.
- A second sign-in never restarts a plan. A plan that is not built is tagged `Follow up not started` on the person, so it is seen.
- With `DEMO = "1"` the public page takes only `example.com` emails and `555-01` numbers.

## What was run

On 2026-12-31, against my own Follow Up Boss trial with made-up people: `apply --write` created 8 templates, updated 11 and added the 2 consent fields, and a second run changed nothing. `test --write` with the live page passed 51 of 51 checks, including one person per email after two sign-ins, a plan running for each sequence, every template preview filled in with the person's name, no text sent, no plan for an unticked box, and a paused plan after unsubscribing. The plans used were ready made stand-ins. Nothing was sent to anyone, and the voicemail Zap and BombBomb connection were not built.

Two things the real account showed that the API reference does not spell out: the text template preview wants `personId` where the email one wants `mergePersonId` (the wrong one fills the name in as blank), and moving a person to Trash pauses their action plans without restarting them when they come back.

```bash
pip install segno==1.6.6 opencv-python-headless
python -m unittest test_openhouse test_fubkit   # 43 tests against a stand-in server, needs Node 22, no account or key
python mutants.py                               # 32 guards broken on purpose, all caught (2026-12-31)
```

The API calls to apply a plan are marked for retirement with Follow Up Boss's Automations 2.0 rollout, with no date given.
