# SendGrid API: where each rule comes from

Retrieved 2026-12-29 with `webread.cjs` from Twilio SendGrid's documentation and its own Python library. No SendGrid account was used and no fixture is `observed`: the stand-in in `tests/fakes/sendgrid.py` is a reading of these pages.

Provenance tags: `doc` means read on the vendor's page or source. `ASSUMED` means the page does not state it.

| Rule | Provenance | Source URL |
|---|---|---|
| `POST /v3/mail/send` on `https://api.sendgrid.com` with `Authorization: Bearer <key>`; `personalizations` and `from` are required; `subject` and `content` unless `template_id` is given; a template id beginning `d-` takes `dynamic_template_data`; `custom_args`; 202 means accepted | doc | https://www.twilio.com/docs/sendgrid/api-reference/mail-send/mail-send |
| The accepted answer carries an `X-Message-Id` header | ASSUMED | the page lists the status codes and not the response headers |
| A 429 means the message was not accepted, and may carry `Retry-After` | ASSUMED | the page does not describe rate limit answers |
| `GET /v3/asm/suppressions/global/{email}` answers `{"recipient_email": ...}` for a global unsubscribe and `{}` otherwise | doc | https://www.twilio.com/docs/sendgrid/api-reference/suppressions-global-suppressions/retrieve-a-global-suppression |
| `GET /v3/suppression/bounces/{email}` answers an array of `created`, `email`, `reason`, `status` | doc | https://www.twilio.com/docs/sendgrid/api-reference/bounces-api/retrieve-a-bounce |
| Events arrive as a JSON array with `email`, `event` and, on a bounce, `type` (`bounce` is a hard bounce, `blocked` a soft one); `spamreport`, `unsubscribe`, `group_unsubscribe` | doc | https://www.twilio.com/docs/sendgrid/for-developers/tracking-events/event |
| Signature in `X-Twilio-Email-Event-Webhook-Signature`, time in `X-Twilio-Email-Event-Webhook-Timestamp`, ECDSA over SHA-256 of the timestamp followed by the raw bytes | doc | https://www.twilio.com/docs/sendgrid/for-developers/tracking-events/getting-started-event-webhook-security-features |
| The signature is base64 and the verification key is the body of a PEM public key | doc | https://github.com/sendgrid/sendgrid-python/blob/main/sendgrid/helpers/eventwebhook/__init__.py |

No time window is applied to the signature's timestamp: putting an address on the list twice changes nothing, so a redelivered or replayed event does no harm, and a window could refuse SendGrid's own retries.
