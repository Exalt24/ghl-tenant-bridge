# Sales morning report from HighLevel

![The morning page built from the made-up sample company](docs/morning-report.png)

The page a manager opens before the 8:30 sales meeting: each salesperson's new leads, contacted, outstanding, calls, follow-ups, overdue follow-ups, quotes sent, sales won, conversion, solar kW, battery kWh and monthly target progress, with the problems written as sentences and the names behind every number. It writes one HTML page and one workbook for Excel or Google Sheets.

```bash
pip install -r requirements-dev.txt
python report.py --sample                                   # a made-up solar company, no account needed
GHL_PIT=... python report.py --location <id> --config config.json   # a real sub-account, read only
```

`config.example.json` names the pieces that differ per account: the quote stage, the custom fields for kW, kWh, other products and lost reason, targets and commission per salesperson, and the time zone.

## What the sample prints

The sample company, its salespeople and leads are generated from a fixed seed, so every run prints the same page. Run on 2026-12-30:

```
Salesperson A has 5 leads that haven't been contacted, 9 overdue follow-ups and 5 quotes that haven't been followed up.
Salesperson A is at 13% of the monthly target with 57% of the business days gone.
...
2 leads have no salesperson.
2 sets of duplicate contacts to merge.
1 lost opportunity this month with no reason recorded.
```

## What counts

| Column | Counted as |
|---|---|
| New leads | Contacts of type lead added since the last meeting (a Monday covers the weekend) |
| Contacted | Of those, the ones with an outbound call, text or email that did not fail. HighLevel's own "Opportunity created" timeline entries do not count |
| Outstanding | Every lead never contacted, of any age, unless its deal is already won or lost or it is marked do not disturb |
| Calls | Outbound call messages since the last meeting |
| Follow-ups | Outbound touches after a lead's first one, since the last meeting |
| Overdue | Open tasks past their due time |
| Quotes sent | Opportunities whose quote date (a custom field, or else the move into the quote stage) falls since the last meeting |
| Quotes not followed up | Open, quoted at least 3 days ago, no outbound touch since |
| Sales won, conversion | Won since the last meeting; won divided by won plus lost, month to date |
| Target | Month to date won value against the salesperson's target, beside the share of business days gone |

The lists behind the page also show unassigned leads, open deals gone quiet, lost reasons, duplicate contacts (same phone in local or international form, or same email), incomplete records and older leads worth calling again.

## How it was checked

17 tests on hand-worked mornings and on a stand-in server that answers in the shapes a HighLevel developer sandbox returned, and `mutants.py` breaks 17 rules one at a time: 17 of 17 caught on 2026-12-30. The reader only issues GET requests, and a test fails if it sends anything else.

The same day it was run read only against a HighLevel developer sandbox of mine with test contacts (10 contacts, 7 opportunities, 1 user), which is where the response shapes and the pagination fields come from. That account has no solar fields, call log or quote stage, so the solar columns are proven on the sample data only. It has not been run on a company's live account.

## Limits

- One read pass, no schedule. A morning run would be a scheduled job calling the same command.
- Tasks and messages are read contact by contact, so a large account takes a while under HighLevel's rate limit.
- A call made on a phone that HighLevel does not log is invisible to it.
