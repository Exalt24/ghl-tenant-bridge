# Lead follow-up in HighLevel: one opportunity, one task, one message, and reminders that stop

A new enquiry makes exactly one opportunity in a `Lead follow-up` pipeline, one task for the owner and one follow-up email. A reminder goes out after a wait unless the lead replied, booked a call or opted out. It was built by hand in the HighLevel UI in the free developer sandbox (sub-account `ASC Test Tenant B`) and run with six invented contacts at `example.com` addresses through API v2. Every number below comes from the run files in [test-runs/](test-runs/), dated 2026-12-10.

## One-pager

| | |
|---|---|
| **Trigger** | Form submitted, filtered to the form `Lead follow-up enquiry (test)`. A second trigger, Contact tag `test-enquiry`, starts the same steps in the sandbox (see [Limits](#limits)). |
| **1. Opportunity** | Create or update opportunity in pipeline `Lead follow-up`, stage `New enquiry`, named `Enquiry <first> <last>`. |
| **2. Duplicate gate** | If the contact already has the tag `followup-started`, the run ends here. Otherwise the tag is added and the steps below run. |
| **3. Task** | `Call new lead: <first> <last>`, assigned to `Team Member Test`, due in 1 day. |
| **4. Follow-up email** | Subject `Thanks for your enquiry, <first>`, text from Quick compose. |
| **5. Wait** | `Wait before reminder`. Set to 2 minutes in the sandbox copy so a run can be watched. Set it to 2 days for real use. |
| **6. Stop check, then reminder** | If the contact now has `followup-stopped` or `do-not-contact`, nothing is sent. Otherwise the reminder email `Checking in on your enquiry, <first>` goes out. |

**Stop rules.** A second workflow, `Lead follow-up stop rules`, starts on any of four events: Customer replied, Appointment status (booked), Contact DND (switched on), Contact tag `do-not-contact` added. When the contact is in a follow-up (tag `followup-started`) it adds the tag `followup-stopped` and runs Remove from workflow on the main workflow, so the waiting contact leaves it. The main workflow also checks the two stop tags just before the reminder, and its own setting Stop on response is on, so a stop does not depend on one mechanism.

**Duplicate handling.** The same email is one contact (HighLevel matches on email). The opportunity step has "Allow duplicate opportunities" off, which is its default, so a second submit updates the existing opportunity. The `followup-started` gate then ends the run, so there is no second task and no second email. A submit that arrives while the first is still in the wait is skipped by HighLevel itself because the contact is already in the workflow.

![Main workflow, triggers](screenshots/lead-followup/06-main-workflow-triggers.png)

![Main workflow, steps](screenshots/lead-followup/11-main-workflow-steps.png)

![Stop workflow](screenshots/lead-followup/07-stop-workflow-canvas.png)

## What ran

One script, [tests/lead_followup_live.py](../tests/lead_followup_live.py), started six invented leads together on 2026-12-10 at 01:10 UTC (the account clock reads 7:10 pm on 9 December, Chicago time). For each lead it read back the contact and its tags, the opportunities in the pipeline, the tasks, and the conversation's message log, then saved a `.txt` page and a `.json` file. The wait step was set to 2 minutes; the control leads' reminders arrived 122 seconds after their follow-up email, and the stopped leads were read back 190 to 197 seconds after theirs.

| Scenario | Run file | What happened | Read back |
|---|---|---|---|
| Normal lead | [normal](test-runs/2026-12-10-lead-follow-up-normal.txt) | Submitted once | 1 opportunity in `New enquiry`, 1 task, 1 follow-up email, 1 reminder 122 s later |
| Same email three times | [duplicate](test-runs/2026-12-10-lead-follow-up-duplicate.txt) | Second submit 14 s after the first (still in the wait), third after the reminder | 1 contact, 1 opportunity, 1 task, 1 follow-up, 1 reminder. The third submit's log shows Create or update opportunity, then the `Repeat submit` branch, then the end ([log](screenshots/lead-followup/14-execution-log-repeat-submit.png)) |
| Lead replies | [reply](test-runs/2026-12-10-lead-follow-up-reply.txt) | An inbound email reply posted to the conversation 10 s after the follow-up email | Tag `followup-stopped`, 0 reminders |
| Lead books a call | [booked](test-runs/2026-12-10-lead-follow-up-booked.txt) | An appointment created with `toNotify` true on the calendar `Discovery call (API demo)` | Tag `followup-stopped`, 0 reminders |
| Opt out by Do Not Disturb | [optout-dnd](test-runs/2026-12-10-lead-follow-up-optout-dnd.txt) | Contact switched to `dnd: true` | `dnd` true, tag `followup-stopped`, 0 reminders |
| Opt out by tag | [optout-tag](test-runs/2026-12-10-lead-follow-up-optout-tag.txt) | Tag `do-not-contact` added | Tag `followup-stopped`, 0 reminders |

Every lead also had exactly 1 opportunity and 1 task `Call new lead: <name>` assigned to `Team Member Test`, and 1 follow-up email in the log. The stop workflow's own log shows `Mark follow-up stopped` and `Remove from workflow` executed for each stopped lead ([log](screenshots/lead-followup/15-execution-log-stop-workflow.png)).

**The checker.** [tests/ghl_lead_followup.py](../tests/ghl_lead_followup.py) holds the rules and [tests/ghl_lead_followup.test.py](../tests/ghl_lead_followup.test.py) reads the six saved `.json` runs with no network: one opportunity per email, one first-contact task, one follow-up, a reminder for the control leads, no reminder after a stop, and a zero only counted after the wait that the control lead measured in the same run. It then edits copies of the runs (a second opportunity, a late reminder, a missing reminder on the control, a zero read too early) and requires each to fail. 53 checks pass, and each of 18 mutants that remove one rule is caught ([tests/ghl_lead_followup_mutants.py](../tests/ghl_lead_followup_mutants.py)), run on 2026-12-10. The first full run of the script, before the measured wait was added to the checker, had its control reminders arrive after 4 minutes 12 seconds instead of 2, so the wait is not exact. That run's files were replaced by this one.

After the run the six contacts and their opportunities were deleted from the sandbox, so a re-run starts clean. The run files are the record.

## Handover: where to change what

Everything is under **Automation > Workflows** in the sub-account. Open `Lead follow-up with stop rules` for the follow-up and `Lead follow-up stop rules` for the stop rules. After any change press **Save**, then switch **Publish** on. A change applies to contacts who enter afterwards.

**Message text (welcome and reminder).** Open the workflow, click the step `Send follow-up email` (or `Send reminder email`, below the stop check). The subject is the Subject box and the body is in Type your message. `{{contact.first_name}}` is the lead's first name. Save action.

![Email subject](screenshots/lead-followup/09-email-subject.png)

![Email body](screenshots/lead-followup/10-email-body.png)

**Wait time.** Click `Wait before reminder`. Time period and Unit set the wait. The sandbox copy is 2 minutes, a client copy would be 2 days. Save action.

![Wait step](screenshots/lead-followup/12-wait-step.png)

**Task owner and due date.** Click `Create task for the owner`. Assign to picks the person, Due date sets the days. Title and description take the same merge fields. Save action.

![Task step](screenshots/lead-followup/08-task-owner-and-due-date.png)

**Stop rules.** Open `Lead follow-up stop rules`. Each box in the top row is one stop event: click a box to change it (for example, which tag counts as an opt out), or Add new trigger for another event. The steps underneath decide what a stop does. The main workflow's own switch is under its **Settings** tab, Stop on response.

![Workflow settings](screenshots/lead-followup/13-workflow-settings.png)

**Duplicate handling.** In `Lead follow-up with stop rules` click `Create or update opportunity`. The two switches "Allow opportunity to move to any previous stage" and "Allow duplicate opportunities" stay off. Do not delete the `Already started?` step or the tag `followup-started` it checks.

![Opportunity step](screenshots/lead-followup/04-action-create-or-update-opportunity.png)

**Pipeline and stages.** Opportunities > Pipelines > `Lead follow-up`. The stages are New enquiry, Replied, Call booked and Opted out. The workflow only fills New enquiry. Moving a card to the other stages is done by the owner by hand.

![Pipeline](screenshots/lead-followup/02-pipeline-list.png)

## Limits

- **The published form was not submitted by a script.** It ends in a Cloudflare "Verify you are human" check. The script filled the form and pressed Submit once and the page answered "Please complete the challenge and try again"; it did not click the check. The runs start the same steps through the Contact tag `test-enquiry` trigger on the same workflow, after the contact is created through the API with the form's source. One real submit by a person is the missing step.
- **No message left the sandbox.** Email sending is blocked for sandbox agencies, so each email shows as failed in the message log with the error "Email sending is blocked for sandbox agencies". The log still shows that the step ran and when. SMS is refused on this agency, and no SMS step is used.
- **The reply is a message posted to the conversations API,** not mail from a mail server. No phone system exists in the sandbox, so no call, voicemail or text was placed.
- **The booking stop fires on any appointment event.** The trigger has no status filter, so a cancelled or rescheduled appointment also counts as a stop.
- **The wait in the sandbox copy is 2 minutes.** Measured gaps from follow-up email to reminder are in the table above. A 2 day wait was not watched.
- **Stage moves are manual.** Replied, Call booked and Opted out are not set by the workflow.
- **Two submits in the same second were not tested.** The `followup-started` tag is written after the opportunity step, so two runs that start together could both pass the check before it lands. The runs here put the second submit 14 seconds after the first and the third after the reminder.
- **A Contact tag trigger only fires for tags added after the workflow is published.**
- **The opportunity action shows a deprecation notice** in the builder. It worked for these runs.
- **Workflow status per contact is not in the API.** It was read from the tags (`followup-started`, `followup-stopped`), the message log and the execution logs.

## Re-running it

```bash
GHL_SANDBOX_PIT_FILE=<file holding TENANT_B_PIT=...> python tests/lead_followup_live.py   # about 8 minutes, six leads at once
python tests/ghl_lead_followup.test.py       # offline: reads the saved runs, then doctored copies that must fail
python tests/ghl_lead_followup_mutants.py    # each mutant removes one rule, the test must go red
```

The live script is opt-in and exits 2 without the token file, so CI never runs it. `tests/submit_form.cjs` is the headless form filler that hit the human check.
