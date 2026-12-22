# Pipedrive pipeline report

Shows where a seller pipeline is stuck. For each stage it counts open deals, deals with no completed activity (nobody has contacted them), deals with no next step and deals that have sat in the stage for more than 7 days, then the win rate over closed deals.

```bash
PIPEDRIVE_API_TOKEN=... python report.py
python -m unittest test_report   # 6 tests, no account or token
```

It only reads: `GET /api/v2/deals` with the two activity counts and `GET /api/v2/stages`, following the page cursor to the end. It was written from Pipedrive's v2 API reference and tested against a stand-in server built from it, with made-up deals.
