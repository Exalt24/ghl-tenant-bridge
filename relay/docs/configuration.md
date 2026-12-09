# Configuration

Back to the [relay README](../README.md).

`RELAY_CONFIG` is a JSON file path or an inline JSON string, holding names only (see `config.example.json`). A literal secret in it is refused by name. Every `*_env` value is the name of an environment variable.

| variable | meaning |
|---|---|
| `RELAY_ENV` | `dev`, `test` or `prod`. Unset means prod. |
| `RELAY_LIVE` | Only the exact value `1` allows a non local https sink or pull URL. Without it a real vendor URL is refused when the config loads. |
| `DATABASE_URL` | Postgres. Without it SQLite is used at `RELAY_DB_PATH`. |
| `RELAY_DB_PATH`, `RELAY_INLINE_WORKER` | SQLite in prod is refused unless both are set (an absolute path on a mounted volume, and the worker running as a thread in the same container). A separate `worker --once` service or a pull service needs Postgres. |
| `RELAY_INGEST_TOKEN`, `RELAY_INGEST_TOKEN_PREVIOUS`, `RELAY_ADMIN_TOKEN` | At least 16 characters. The admin token must differ from the ingest tokens. |
| `RELAY_AUTH_COGNITO`, `RELAY_COGNITO_USER_POOL_ID`, `RELAY_COGNITO_APP_CLIENT_ID` | `RELAY_AUTH_COGNITO=1` accepts an Amazon Cognito access or ID token on the human routes (`/me`, `/tenants/<tenant>/summary` and the two admin routes), beside the static admin token. The other two name the user pool (such as `us-east-1_AbCdEfGhI`) and the app client, and the relay refuses to start when the switch is on and either is missing or malformed. Unset or `0` leaves every route as it was. Only the web role reads them. |
| `RELAY_COGNITO_JWKS_URL` | For a local Cognito compatible emulator only: the address of the pool's key document, used in place of the one derived from the pool id. Refused in prod, and outside prod it must be a local host unless `RELAY_LIVE` is 1. |
| `ALERT_WEBHOOK` | A Slack webhook for relay alerts, one digest per sink per 15 minutes. Without it the digest goes to the log as `RELAY_ALERT`. |
| `RELAY_WORKER_INTERVAL_S` | Idle wait between passes, default 5. |
| `RELAY_LEASE_MIN_S` | The floor of a delivery's lease in seconds, default 300, at least 1. A lease is never shorter than three sink timeouts whatever this says, so lowering it only helps a test or a recovery drill. |
| `RELAY_DEFAULT_REGION` | How a phone with no country is read by the send time contact check and by `python -m relay.import_history`: `US` (default), `CA`, `PH`, `GB`, `AU`, `NZ`, `IN`, `SG` or `IE`. Both must agree, so set it once for the whole deployment. |
| `RELAY_HEALTH_MAX_HEARTBEAT_AGE_S`, `RELAY_HEALTH_MAX_OLDEST_PENDING_S`, `RELAY_HEALTH_ALERT_COOLDOWN_S` | The limits of `python -m relay.health_check`: 120, 3600 and 3600 seconds by default. A flag of the same meaning wins. |
| `RELAY_TEST_GHL_PUBLIC_KEY` | Test key for signature tests, honoured only when `RELAY_ENV` is `test`. A test asserts nothing shipped sets it. |

## Sinks

Each tenant lists its sinks under `sinks`. Every sink takes `url_env` (the name of the variable holding its URL) and the optional `enabled`, `timeout_s`, `min_interval_s`, `pause_s`, `max_age_s` and `hold_unresolved`. `hold_unresolved` is `true` or `false` (default `false`) and only changes a sink that cannot read back what it sent (Slack, Make): with it on, an ambiguous answer is held for an operator instead of retried, and so is a row whose earlier claim may have posted. A sink that can look the send up (Google Sheets) is unchanged. An identifier or key material (a pixel id, a spreadsheet id, a service account) is never written in `options`: it goes in the sink's `env` map as the name of an environment variable, and the config is refused if a literal one is found.

| sink | `url_env` points at | `apikey_env` | `env` (names of variables) | `options` |
|---|---|---|---|---|
| `slack` | the incoming webhook URL | none | none | none |
| `make` | the custom webhook URL | optional, sent as `x-make-apikey` | none | none |
| `capi` | the Graph base URL with its version, `https://graph.facebook.com/v26.0` | required, the access token | `pixel_id` | `test_event_code`, `live`, `event_map`, `capi_require_click_id`, `click_id_sources`, `default_country_code`, `currency` |
| `sheets` | the Sheets base URL, `https://sheets.googleapis.com` | none | `spreadsheet_id`, `service_account` (the key file JSON) | `sheet`, `columns` |

```json
"sinks": {
  "capi": {
    "url_env": "ACME_META_URL", "apikey_env": "ACME_META_TOKEN", "env": {"pixel_id": "ACME_PIXEL_ID"},
    "options": {"test_event_code": "TEST12345", "currency": "USD", "capi_require_click_id": true}
  },
  "sheets": {
    "url_env": "ACME_SHEETS_URL", "env": {"spreadsheet_id": "ACME_SHEET_ID", "service_account": "ACME_SA_JSON"},
    "options": {"sheet": "Leads", "columns": ["event_id", "received_at", "name", "email", "phone", "utm_source"]}
  }
}
```

Meta Conversions API options:

- `test_event_code` is required unless `live` is true, and the sink sends it until then. It is not a sandbox: events sent with it still reach Events Manager. `live: true` is refused unless the process has `RELAY_LIVE=1`.
- `capi_require_click_id` (default `true`): a lead with none of `fbc`, `fbp`, `fbclid` or a `source` listed in `click_id_sources` is `skipped` with the reason `no click id`, so an import or a walk in is never reported to Meta as an ad conversion. Set it to `false` to send every lead that has an email, a phone, an `fbc` or an `fbp`.
- `click_id_sources`: lead `source` names that count as a click id (a list of strings, default empty).
- `event_map`: extra `type` to event name pairs on top of the defaults (`ContactCreate` and `Lead` to `Lead`, `AppointmentCreate` to `Schedule`, `OpportunityStatusUpdate` with status `won` to `Purchase`). The event `type` must be in the body: a delivery with no `type` is skipped and raises an alert (see the workflow route in [routes](routes.md)).
- `default_country_code`: 1 to 3 digits, no plus, applied to a phone that starts with a single `0`. `currency`: a three letter code, required for a `Purchase`.

Google Sheets options: `sheet` is a bare sheet name (letters, digits and underscore, no spaces or quotes) and `columns` is a list that starts with `event_id`, chosen from `event_id`, `received_at`, `event_type`, `name`, `email`, `phone`, `city`, `state`, `source`, `status`, `tags`, `utm_source`, `utm_medium`, `utm_campaign`, `utm_content`, `utm_term`, `fbclid` and `gclid`. The sheet must be shared with the service account's email. A lead with no value for a column leaves that cell empty, and Google reads a column that is empty in every row as the end of a table, so a sheet whose leads never carry `utm_campaign` would have its next row sent to another column. The append therefore names column A as its range (`Sheet1!A:A`): the page says the range is searched for the table and the row goes after its last row at its first column, and column A always holds the event id, so no layout, default or custom, can split it.

## Per tenant blocks added in tier 3

```json
"fathom": {"secret_env": "ACME_FATHOM_SECRET", "slack": true, "tolerance_s": 300, "max_body_bytes": 2097152},
"pulls": {
  "meta_insights": {"base_url_env": "...", "token_env": "...", "account_env": "...", "days": 28, "limit": 500},
  "windsor": {"base_url_env": "...", "api_key_env": "...", "label": "main", "days": 28},
  "fathom": {"base_url_env": "...", "api_key_env": "...", "days": 28, "include_summary": false}
}
```

- The Fathom secret must be `whsec_` followed by base64 of at least 16 bytes. `slack: true` needs an enabled Slack sink for the tenant, and only that sink ever gets a meeting.
- A pull base URL goes through the same `RELAY_LIVE` guard as a sink URL. The Meta base URL includes the Graph version (`https://graph.facebook.com/v26.0`).
- `days` is at most 365. A Windsor `label` is stored as the account of every row.
- A token, an API key and a secret are masked by value in every log line.
