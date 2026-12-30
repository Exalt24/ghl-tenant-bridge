# Open house sign-in for Follow Up Boss

A QR code per listing opens a short sign-in form. Each visitor is sent into Follow Up Boss as a `Visited Open House` event, and the listing's action plan is started for them.

The plan starts only when the visitor ticks the follow up box, and only once: a person who was ever on that plan (running, paused or finished) is left alone. If the account has archived the lead source (a `204` from `/events`), nothing further is called.

```bash
pip install segno==1.6.6
python openhouse.py qr listings.example.json --base-url https://your-host.example
FUB_API_KEY=... python openhouse.py serve listings.example.json
pip install opencv-python-headless
python -m unittest test_openhouse   # 8 tests, no account or key
python mutants.py                   # 5 guards broken on purpose, all caught (2026-12-30)
```

It calls `POST /v1/events`, `GET /v1/people?email=`, `GET /v1/actionPlansPeople` and `POST /v1/actionPlansPeople`. It was written from Follow Up Boss's API reference and tested against a stand-in server built from it, with made-up visitors. On 2026-12-31 it also ran against a Follow Up Boss trial account: a made-up visitor who signed in twice was put on the account's Open House Leads plan once and existed once. The reference marks the apply-a-plan call for retirement with their Automations 2.0 rollout, with no date given.

`serve` listens on 127.0.0.1, so put it behind the TLS proxy or tunnel that the QR codes point to.
