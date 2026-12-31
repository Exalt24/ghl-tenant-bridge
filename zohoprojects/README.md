# zohoprojects

Hours and cost against what was approved, from Zoho Projects.

- Logs time against a task (`POST /api/v3/portal/{portal}/projects/{project}/log`).
- Reads every task in a project, adds up logged hours per task list, prices them at the hourly rate and says which lists are within budget, need a yes before going on (80 percent used), are over, or have no approval on file.
- OAuth with a refresh token. An expired access token is refreshed once.

```bash
python zohoprojects.py config.json
```

`config.json` holds `zoho` (portal, client_id, client_secret, refresh_token), `project`, `approved_hours` per task list and `hourly_rate`.

```bash
python -m unittest test_zohoprojects
```

It was written from Zoho's API documentation and checked against a stand-in server in the tests.
