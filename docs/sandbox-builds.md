# HighLevel sandbox builds

Each build below was made in a HighLevel sandbox, and each page it links to holds the steps, the read back and the limits.

A HighLevel lead welcome workflow with a Make.com scenario, built and run in a sandbox, is written up in [docs/lead-welcome-workflow.md](lead-welcome-workflow.md).

A four stage HighLevel pipeline filled and moved by a workflow, a two page funnel and a course with a text lesson and a free offer were built in the same sandbox on 2026-11-10 ([docs/pipelines-funnels-memberships.md](pipelines-funnels-memberships.md)).

The funnel is published on a free `dynv6.net` subdomain and both pages load signed out, but a form submission through it was not completed because Cloudflare Turnstile errored in the automated browser.

The SMS step was refused with "Trial mode not enabled for this agency".

A custom field set on a contact, a custom value changed and read back, and a calendar with a booking made and removed were done through the API in the same sandbox on 2026-11-10, with an offline test (53 checks, 25 of 25 mutants caught) that runs in CI ([docs/custom-fields-values-calendars.md](custom-fields-values-calendars.md)).

A snapshot of the built sub-account (the form, both workflows, the pipeline, the funnel and the course, 11 assets) was created and read back on 2026-11-10, and the white label, single sign on, branded app and phone number pages were opened read only and quoted ([docs/snapshot-and-settings-check.md](snapshot-and-settings-check.md)).

The white label domain and single sign on through a free Auth0 tenant were then set up and tested, and both were switched off again ([docs/white-label-and-sso.md](white-label-and-sso.md)).

On 2026-12-05 an inbound Voice AI receptionist for a made-up HVAC company was built through the API in the sandbox (prompt, booking calendar, contact fields, booking, transfer and data extraction actions), read back and re-run without duplicates.

The sandbox has no phone number, so no call was placed.

The offline test (54 checks, 30 of 30 mutants caught) runs in CI ([docs/voice-ai-hvac-receptionist.md](voice-ai-hvac-receptionist.md)).

On 2026-12-10 a lead follow-up was built in the same sandbox and run with six invented contacts through API v2: one opportunity, one task and one email per lead, a reminder after a wait, and the reminder stops when the lead replies, books a call or opts out.

The same email submitted three times still gave one opportunity, one task and one email.

All six runs read back as expected (the control reminders arrived 122 seconds after the email, the four stopped leads had none), and an offline checker over the saved runs (53 checks, 18 of 18 mutants caught) runs in CI.

The published form ends in a Cloudflare human check, so the runs started the same steps through a tag trigger, and the sandbox blocks email sending, so every email shows as failed in the message log ([docs/lead-followup.md](lead-followup.md)). <!-- NEG-OK -->
