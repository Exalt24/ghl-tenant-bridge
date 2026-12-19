# Acquisity: what was run against the real service on 2026-12-19

A free Acquisity account was made on 2026-12-19 with the project mailbox (sign-up form, then the verification link by email, no card and no human check). Onboarding named the workspace Lakbay and the plan screen read "Start with Base, no card needed" with Base at $0 a month, so the Base plan was kept. A workspace API key with Read and write access was made under Settings, API keys. The key and the account login are stored outside this repository and are not printed here.

## Run by hand with plain HTTP, before the client existed

| Call | Answer |
|---|---|
| `GET /v1/me` | 200. Credential kind `workspace_api_key`, `readOnly` false, scopes include `campaigns:write` and `webhooks:write`, one workspace. `RateLimit-Limit` 600. |
| `GET /v1/workspaces` | 200, one workspace. |
| `GET /v1/workspaces/{id}/campaigns` | 200, an empty list. |
| `GET /v1/workspaces/{id}/sending-accounts` | 202 with a `Location` header, then the operation `succeeded` with `accounts` empty and the warning "Sending isn't set up for this workspace." |
| `GET /v1/workspaces/{id}/campaign-setup` | 202, then `succeeded` with `provider_not_configured` and `canCreateDraftCampaign` false. |
| `POST /v1/workspaces/{id}/campaigns` with the name "Toolkit check 2026-12-19" and an `Idempotency-Key` | 202, then the operation `failed` with `failed_precondition`, not retryable: "Sending isn't set up for this workspace. Set it up in Acquisity, then run this again." The campaign id then answered 404. |
| `GET /v1/workspaces/{id}/webhooks` | 200, `{"data":[]}`. |
| `GET /v1/workspaces/{id}/people` | 200, an empty list. |

## Run through this repository's client

The `Acquisity` client in `outbound/outbound/acquisity.py` was pointed at the real service with `OUTBOUND_LIVE=1`:

- `me()` read the same workspace and scopes as above.
- `sending_accounts()` followed the 202 and the `Location` operation and returned an empty list with the warning that sending is not set up.
- `python -m outbound acquisity-create --name "Toolkit check 2026-12-19 b" --sequence <one step file>` exited 1 and printed `acquisity: bad_request (creating the campaign failed: failed_precondition)`. No campaign exists as a result.

## Not run for real

Setting a sequence, adding leads, reading validate and metrics on a campaign, creating a webhook and the webhook signature were never run against the service, because a campaign cannot be created until sending is set up in the workspace. The shape of the `result` of a finished `campaign.create` and the HMAC key bytes of the webhook signature are ASSUMED in `outbound/contracts/acquisity/SOURCE.md`. Setting up sending means buying ready-warmed inboxes or connecting an own mailbox, which was not done. Launching a campaign sends real email and was never called; the client has no launch call.
