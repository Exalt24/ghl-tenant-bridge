# Follow Up Boss setup kit

A plan file for a realtor's follow up, loaded into Follow Up Boss through its official API, with an open house sign-in page that starts a follow up only for people who asked for one, and a scheduled job that retries, records consent, pauses and reports.

Sign-in page (made-up listing, takes made-up contacts only): https://openhouse-signin.dcruz-666.workers.dev/signin?listing=12-sample-street

<img src="qr/12-sample-street.png" width="160" alt="QR code for the sample listing's sign-in page">

## What is in the folder

| File | What it does |
|---|---|
| `plan.json` | The whole setup in one place: 14 email and 5 text templates, 6 follow up sequences with day offsets and channel, tags, consent basis, listings and the sender's details. Sample content. |
| `fubkit.py` | Checks the plan, says what the account still lacks, creates the templates and fields, records consent from a CSV file, puts made-up leads through every sequence and prints PASS or FAIL. Writes nothing without `--write`. |
| `worker.mjs`, `lib.mjs` | A Cloudflare Worker with the sign-in, unsubscribe, privacy and video pages. |
| `job.mjs` | The Worker's job, every five minutes. |
| `BUILD_SHEET.md` | Generated from the plan: every step to go live in order, the clicks only an account owner or admin can do, the monthly bill and the tasks a person still does. |
| `openhouse.py` | A smaller sign-in served from your own machine, for a run with no Cloudflare account. It saves the visit and applies one plan per listing from `listings.example.json` on a tick. It has none of the Worker's voicemail box, unsubscribe page, consent record, retries or scheduled job, so it is not for real visitors. |

## Run it

```bash
python fubkit.py check                  # no account needed
export FUB_API_KEY=...                  # Admin > API in Follow Up Boss
python fubkit.py preflight              # what the account still lacks
python fubkit.py apply                  # dry run; add --write, and --overwrite to replace edited wording
python fubkit.py consent --csv old.csv  # email,basis,date for contacts already there; add --write
python fubkit.py test --write --stand-in --worker-url https://your-worker.workers.dev
python fubkit.py retire --write         # move the made-up leads to the Trash stage
python fubkit.py sheet                  # rebuild BUILD_SHEET.md after editing the plan
python fubkit.py qr                     # one QR code per listing (pip install segno==1.6.6)

npx wrangler deploy                     # creates the database and the schedule; set site_url first
npx wrangler secret put FUB_API_KEY
```

Cloudflare's free plan allows five scheduled triggers per account. On an account with all five in use, the deploy uploads the Worker but not its schedule, and the job does not run.

`--stand-in` is for an account where the action plans are not built yet: the API cannot create them, so the test uses one of Follow Up Boss's ready made plans and says so on each line.

## What the rules are

- A follow up starts only for a ticked box, on a box for email and text and a separate one for voicemail. The wording version, time and choices are written on the person's timeline. A visitor who already has an agent is not followed up.
- Only a tick on the text box gives the lead source that carries the automatic first text.
- Implied consent has an end. `check` refuses a sequence that still sends after 6 months from an inquiry or 2 years from a purchase, and the job records the basis from each inquiry and pauses plans once it has run out. A yes or a no on file is never written over. A past or listing client counts as business done from the day their client plan starts if nothing is on file for them, if their inquiry or last purchase is less than two years old, or if they are listing again after a purchase of any age, and an earlier "I already have an agent" answer is dropped then. A step of the job that fails is counted in the weekly task.
- Every email template carries the sender's business, brokerage, mailing address, contact details and an unsubscribe link. A text template carries the agent's first name, business, brokerage and the link, with no mailing address.
- The business, brokerage and phone come from `sender` in the boxes, footers and voicemail script. Once `DEMO` is off, `check`, which every deploy runs, refuses the sample values.
- Unsubscribing tags the person, records consent as withdrawn and pauses their running plans. The job pauses them again if a rule in the account enrols them again, within five minutes.
- A sign-in or unsubscribe the account does not take is kept in D1 and tried again, and after three tries becomes a task. A second sign-in never restarts a plan.
- Once a week the job writes a task with the counts, which also shows it is still running.
- With `DEMO = "1"` the public page takes only `example.com` emails and `555-01` numbers, and the job only retries and writes the weekly task. With it off, the job works on every contact and action plan in the account.

## Known limits

- The job pauses through the action plan API, which Follow Up Boss has marked for retirement with Automations 2.0. It cannot pause a 2.0 automation.
- A pause can be up to five minutes late, and longer on a large account while the job works through it, so a day 0 email may already have gone.
- The daily cap and the retry queue count on one job running at a time. Nothing locks two runs that overlap.

## What was run

On 2026-12-31, against my own Follow Up Boss trial with made-up people, and the Worker deployed in demo mode:

- `apply --write --overwrite` added the Listing video field and updated 19 templates, and a second run changed nothing.
- `test --write` with the live page passed 52 of 52 checks, including one person per email after two sign-ins, a plan running for each sequence, every template preview filled in with the person's name, no text sent, no plan for an unticked box, and a paused plan after unsubscribing. The plans used were ready made stand-ins.
- The scheduled handler was run on Cloudflare in `wrangler dev --remote --test-scheduled` sessions, on the deployed database, after made-up records were set up for it. With demo mode on it left the records alone. With it off it paused the plan of an unsubscribed person and of one whose implied consent had run out, and recorded consent for a new inquiry. An earlier run the same day also saved a waiting sign-in, paused the lead plan of a new past client and wrote the weekly task, in 22 outside requests. My Cloudflare account has all five free triggers in use, so the demo Worker has no schedule of its own and a failed sign-in on it is not retried. On a borrowed trigger the same day, the five minute schedule fired on Cloudflare in demo mode with no errors, and the trigger was then given back.
- `preflight` reported the trial's missing inbox, texting number, system key and action plans.

Nothing was sent to anyone, and the voicemail Zap and BombBomb connection were not built.

Two things the real account showed that the API reference does not spell out: the text template preview wants `personId` where the email one wants `mergePersonId` (the wrong one fills the name in as blank), and moving a person to Trash pauses their action plans without restarting them when they come back.

```bash
pip install segno==1.6.6 opencv-python-headless
python -m unittest test_openhouse test_fubkit test_fubworker test_job test_jobclients test_corpus  # 104 tests against a stand-in server, needs Node 22, no key
python mutants.py                                        # 103 guards broken on purpose, all caught (2026-12-31)
```

The API calls to apply a plan are marked for retirement with Follow Up Boss's Automations 2.0 rollout, with no date given.
