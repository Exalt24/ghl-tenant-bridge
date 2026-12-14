# A Voice AI receptionist for a made-up HVAC business, built through the HighLevel API

An inbound phone agent for an invented heating and air company, `Northline Heating and Air`, made and read back through the HighLevel API v2 on 2026-12-05. It covers what a small HVAC line needs from a first answer: a ZIP code check, caller capture, a booked visit or a callback request, a hand over to a person, and a plan for a transfer that does not connect. No browser and no UI were used.

Everything ran in the free HighLevel developer sandbox, sub-account `ASC Test Tenant B` (location `1VrYtmTq0g67GfzDixqN`), with that sub-account's Private Integration Token. Every name, ZIP list and number is invented. Nothing here is a client system.

## What it is and what it is not

The sandbox has no phone number: the sub-account's phone system needs configuration and HighLevel's own phone numbers are a paid add on ([phone-number-setup.md](phone-number-setup.md)). So the agent was built and read back, and no call was placed. The call log was read and holds 0 calls. The agent's `inboundNumber` is empty on purpose, and the code fails its own read back if a number appears, so a demo number is never claimed that does not exist. That describes the API run of 2026-12-05; test calls from the builder came later and are described under [From the call to a workflow](#from-the-call-to-a-workflow).

What the run proves is that the agent, its prompt, its actions, its calendar and the fields it writes to are all in the account as described, through the same API a build for a customer would use. What it does not prove is how the agent sounds or behaves on a live call. That needs a number and is the next step of a real build.

## What was made

| Part | Made with | Read back |
|---|---|---|
| Agent `HVAC Receptionist (API demo)` with a 2,900 character prompt, a welcome line, 10 minute call cap, `America/Chicago` time zone, a post call email to a made up dispatch address | `POST /voice-ai/agents`, then `PATCH` on a re-run | `GET /voice-ai/agents/{id}`, every setting compared |
| Calendar `HVAC service visit (API demo)`, weekdays 8 to 5, one hour visits | `POST /calendars/` | `GET /calendars/{id}`: open days, slot length, team member |
| Three contact fields: `Caller ZIP code`, `Requested HVAC service`, `Callback window` | `POST /locations/{id}/customFields` | the list, then each field checked |
| Action `Book a service visit` (offers up to 3 open times a day, 3 days ahead) | `POST /voice-ai/actions` (`APPOINTMENT_BOOKING`) | in the agent's action list, calendar id compared |
| Action `Hand over to the on-call person` (a number starting with `+1512555`, which rings nobody) | `CALL_TRANSFER` | number and type compared |
| Three actions `Save caller ZIP code`, `Save requested service`, `Save callback window` | `IN_CALL_DATA_EXTRACTION` | each one's target field id compared |
| Call log | `GET /voice-ai/dashboard/call-logs` | 0 calls |

A second run updated every part in place and created nothing: still one agent, one calendar, three fields and five actions.

## The call design the prompt carries

The prompt has eight headed sections so a reader can find a rule: ROLE, FLOW, EMERGENCIES, SERVICE AREA, BOOKING, HANDING OVER TO A PERSON, WHEN THE TRANSFER DOES NOT CONNECT and NEVER.

- **ZIP check.** The prompt lists the 20 Austin area ZIP codes the made up company serves. A caller outside the list is not booked: the agent says so, saves a callback request and the ZIP, and never guesses at a ZIP it did not hear in full.
- **Caller capture.** Name, a phone number read back digit by digit until the caller says yes, the street address, and what is wrong. The ZIP, the service and the callback window are written to the contact by the three extraction actions.
- **Booking or callback.** The booking action offers open times from the calendar. A visit is said to be booked only after the action confirms it. With no open time the agent takes a callback window instead of promising anything.
- **Human escalation.** The transfer action fires for a request for a person, an upset caller, a question about price, warranty or refund, gas or electrical work, and anything else outside the list. A gas smell, smoke or fumes get one safety instruction first (leave the building, call 911 and the gas company), then the transfer at once, with no ZIP question first.
- **Failed transfer.** If nobody picks up or the call returns to the agent, it apologises once, says a person will call back within one business hour, saves a callback window, and does not try the transfer again. The caller never ends the call without a next step.
- **What it never does.** Quote a price or an arrival time, diagnose a fault, advise on gas or wiring, or say a visit is booked before the action confirms it.

A lint in the code checks the prompt before anything is sent: all eight sections present, every served ZIP in the prompt and no other five digit number in it, the safety rules present, and the length under 8,000 characters. A prompt that fails it stops the run before the first request that creates anything.

## Things the API did that the vendor page does not say

- **The booking action takes at most 3 days ahead.** The page gives `daysOfOfferingDates` as a number with no limit. The sandbox answered `422 Invalid actionParameters for the given actionType` for 4, 5 and 7 and accepted 3 (slots per day 3 and hours between slots 2 were accepted). The first run used 7 and failed this way.
- **One booking action per calendar.** A second action for the same calendar is refused with `400 An action with the same calendar ID already exists`, so an update has to be a `PUT` on the existing action. The code looks actions up by name and updates them.
- **A `PATCH` of an agent takes the location in the query string**, not the body.
- **A new agent starts with a default voice, a 0.9 responsiveness setting and an empty action list**, and `inboundNumber` is null until a number is attached.
- Creating, reading, updating and deleting an agent and its actions all worked with the sandbox token. A probe agent made while exploring was deleted with `DELETE /voice-ai/actions/{id}` (204).

## The code and the tests

- [tests/ghl_voice_ai.py](../tests/ghl_voice_ai.py): the prompt, its lint, the request bodies, the checks on what comes back and the run, built on the same client and helpers as [tests/ghl_setup.py](../tests/ghl_setup.py).
- [tests/voice_ai_hvac_receptionist.py](../tests/voice_ai_hvac_receptionist.py): the live run. It makes real calls, so it only runs when `GHL_SANDBOX_PIT_FILE` names a token file.
- [tests/ghl_voice_ai.test.py](../tests/ghl_voice_ai.test.py): an offline test against a stand-in server written from the vendor page and from the answers above. It refuses what the real API refused (a booking action offering more than 3 days, a second booking action on one calendar, a transfer number with no plus sign, an extraction pointing at no field). It runs with no token and no network, so CI runs it.
- [tests/ghl_voice_ai_mutants.py](../tests/ghl_voice_ai_mutants.py): breaks one guard at a time in a copy of the module and requires the test to go red.

Measured on 2026-12-05: the offline test passes 54 checks and the mutation check catches 30 of 30 mutants. It first let 9 survive, which showed the stand-in server could not return a changed prompt, welcome line, transfer number, calendar or field id, so it was given a way to do that and each guard now has a check that fails without it.

Run it offline:

```
python tests/ghl_voice_ai.test.py
python tests/ghl_voice_ai_mutants.py
```

Run it live (sandbox only):

```
GHL_SANDBOX_PIT_FILE=path/to/token_file python tests/voice_ai_hvac_receptionist.py
```

## From the call to a workflow

The agent also carries a sixth action, `Trigger a workflow`, added in the agent builder on 2026-12-14 and published from the same page session (an action added there is lost if the page is closed before Publish). It starts a published HighLevel workflow, here `After the call: file the lead and alert a person`, which has no trigger of its own because the agent action is the link. The workflow has four steps:

1. Add the contact tag `voice-ai-call`.
2. Create an opportunity named `Phone call: {{contact.name}}` in the `Lead follow-up` pipeline, stage `New enquiry`, source `Voice AI call`.
3. Add a task for the dispatcher, due the next day at 9:00 AM: review the call, read the transcript, then confirm the visit or call back.
4. Send an in-app notification to all users that the receptionist finished a call, with a link to the contact.

The action's condition is the part to tune: the first wording waited for a booked visit and a test call did not start the workflow, so it now fires as soon as the caller has given a name, phone number and street address, and the call carries on with the booking.

What was checked on 2026-12-14, with test calls from the builder's Test Audio panel (a fake microphone playing a recorded caller). With the reworded condition two calls each started the workflow: its Enrollment history shows two rows with the reason `Voice Ai Api`, both Finished. Its Execution logs show the tag step, the opportunity step and the notification step as Executed for both runs, and the contact card shows the tag `voice-ai-call` and the opportunity `Phone call: Daniel Alexis Cruz` in `Lead follow-up`, stage `New enquiry`.

The task step was Skipped both times. HighLevel's own message is `Task cannot be created with both assigned to contact's assigned user or custom assigned user`: the step holds a contact-owner setting and a named user at once, and giving the contact an owner did not change it. The step needs one assignee chosen in it, which this run did not do because the workflow editor in the sandbox did not respond reliably to scripted clicks. Everything else in the chain ran.

All of this is in the free sandbox with an invented heating company and a test contact, and no phone number is attached, so no call came from a phone.

## What a real build adds

A real customer build starts from this and adds what only the customer's account has: their phone number attached to the agent, their real service area and hours, their on call number in the transfer action, the people the tasks and alerts go to (including the one assignee the task step needs), and a round of test calls with the failures written down. HighLevel's phone numbers and call minutes are billed separately from the plan, and Voice AI needs a plan that includes it.
