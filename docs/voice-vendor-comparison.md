# Voice agent vendors for a multi brand call center: build or buy

This compares four ways to run an AI call line for several small brands that share one team: a build on our own SIP stack, Vapi, Retell and HighLevel Voice AI. Every price was read from the vendor's own pricing page on 2026-12-13, in US dollars. The call volume is an assumed example: 3,000 calls a month of 3 minutes each, which is 9,000 minutes. The first call logs from the brands replace it.

## What each option costs

| Option | What the vendor's page says | 9,000 minutes a month |
| --- | --- | --- |
| Build on our own SIP stack with Twilio numbers | Twilio inbound local calls 0.0085 a minute, recording 0.0025 a minute, a local number 1.15 a month. Speech to text 0.0095 to 0.0099, the model 0.0077 to 0.0452 and the voice 0.0146 to 0.0238 a minute, the ranges Vapi's own page shows for Deepgram, OpenAI and ElevenLabs | 385 to 809 for calls and models. Hosting and upkeep are not counted |
| Vapi | Hosting 0.05 a minute, models passed through at cost, its own SIP and numbers at no transport fee. The page's estimate for 1,000 minutes is 82 to 129. The Pro package has a 999 a month minimum, so it does not fit this volume | 738 to 1,161 |
| Retell | Pay as you go 0.07 to 0.31 a minute. The best value stack is 0.105 (voice infrastructure 0.055, its Tell-1 model 0.035, a voice 0.015), the most powerful 0.198. US telephony through Twilio is 0.015 more. Its AI quality assurance costs 0.10 a minute extra | 1,080 to 1,917, plus 900 if its quality assurance is used |
| HighLevel Voice AI | The Unlimited AI Employee plan is 97 a month per sub account, subject to fair use, and Growth is 50 with 100 minutes included. Pay per use speech to speech models run 0.10 to 0.20 a minute. Phone system charges are billed separately and were not read | 291 a month for three sub accounts, or 900 to 1,800 pay per use, plus phone charges |

## What decides it

1. **Call scoring.** Retell charges for it by the minute. On the other three options a rubric script over the stored transcripts costs nothing per call, so the scoring stays ours either way.
2. **Numbers and hand off.** All four take a US number and can pass a call to a person, and Retell stops billing its agent fee once a call is transferred. The difference is who owns the number: Twilio and Telnyx numbers can be moved between options, a HighLevel number lives inside HighLevel.
3. **The data.** Every option can post a call event to a webhook, so the call log, the transcript and the score land in the warehouse and the vendor stays swappable. That is the part worth building first.
4. **What the brands already run.** If they already use HighLevel for leads and scheduling, its Voice AI under one plan per brand is the cheapest by a wide margin and needs no new connection. If not, Vapi or Retell get a pilot live fastest.

## A payback example with stated inputs

Assume a person answering the same 150 hours of calls costs 20 an hour, which is 3,000 a month for talk time alone, before after hours cover. Assume a one time setup of 8,000 for any option. Against the middle of Vapi's range (950 a month) the saving is about 2,050 a month and the setup is paid back in about 4 months. Both inputs are placeholders: the first 90 days replace them with the real call logs and the real hourly cost.

## Recommendation

Run the 6 month pilot on a bought platform, chosen by what the three brands already use, and keep scoring and call logs in our own warehouse. Revisit building at 12 months with real volume. On these prices the gap between building and the middle of Vapi's range is about 4 cents a minute, so 200 a month of upkeep is covered at about 5,100 minutes. At that point the build decision turns on reliability and who carries the pager, and not on price.

Sources: [Vapi pricing](https://vapi.ai/pricing), [Retell pricing](https://www.retellai.com/pricing), [HighLevel AI products pricing](https://help.gohighlevel.com/support/solutions/articles/155000006652-ai-products-pricing) and [Twilio Voice pricing for the United States](https://www.twilio.com/en-us/voice/pricing/us), read 2026-12-13.
