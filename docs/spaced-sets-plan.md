# Learning with Budugu and Spaced Sets

Agreed product plan · 26 December 2026

**Make today finishable.** The old workflow worked well for creating and reviewing topics. It broke down when several long problems came due together. Budugu should answer “What can I actually finish now?” and make the first exercise one tap away. Completing today's plan is a success even while other cards remain overdue.

## The daily experience

1. **Set up in Telegram.** Budugu asks how many minutes are available on weekdays and weekends. Zero means a rest day. All sources start equal. The user can change their preferences in chat, set a temporary focus, pause or resume a source, or change just today's budget. No subject or time budget is baked in.
2. **At 05:00 IST**, send one silent Telegram brief before wake-up. Lead with the selected work, how to attempt it and an estimated time range. Include a short line with total reviews due and unseen cards, a link to Today and a link to All due. Keep the full queue out of the message.
3. **Open Today in Spaced Sets.** Show the same ordered selection, time estimate and progress as Telegram. Use the existing references, notes and rating flow. Show one clear next action. End with “Done for today” and an optional way to keep going. All due stays accessible. The regular dashboard should lead with Today for users who opt in.
4. **At 16:30 IST**, check live progress. Ask once if work remains and time is available. Stay quiet when the plan is finished, the budget is spent, a session is active, the user has passed, or there is no suitable work. Silence ends the conversation for the day. Only an explicit request such as “later at 7” schedules another check. Recheck progress before sending it.
5. **Tomorrow starts fresh.** Rebuild from actual review history and current preferences. A missed session never doubles tomorrow's budget. A rest day or empty queue gets a short, silent morning status and no afternoon prompt.

### Example messages

This example uses a hypothetical 15-minute budget. The topic and counts are real. The time range is illustrative.

> **Today · about 10–15 min**<br>
> Deep-ML · Reshape Matrix<br>
> Explain the approach and complexity from memory, then rate your recall.<br>
> **12 reviews due · 1 unseen**<br>
> Open Today · All due

> Have 10 minutes for Reshape Matrix? You can explain the approach instead of writing the code. Open Today, tell me “later at 7”, or say “skip today”.

| What the user says | What Budugu does |
| --- | --- |
| “I have 10 minutes today” | Refit the remaining plan for today only. Preserve completed work. |
| “Focus on Deep-ML this week” | Favor that source in the shortlist until the focus expires. Keep other sources and due dates intact. |
| “Pause NeetCode” | Exclude it from suggestions until resumed. Its cards remain available in All due. |
| “I want a new one” | Offer an existing unseen card and explain what it replaces if the budget is full. |
| “Skip today” | End today's prompts. Leave every ungraded card untouched. |
| “Add this problem with my notes” | Create the card from supplied material and return a link. |
| “Add this second reference to Reshape Matrix” | Resolve the card, append the reference and preserve its notes, other links and history. Ask only if the target or edit is ambiguous. |

## Scheduling and selection

**Spaced Sets owns scheduling.** Keep the existing FSRS settings, 1- and 3-day learning steps, 1-day relearning step, 90% target retention and any existing daily-practice override. A deliberate user rating in Spaced Sets advances the card's single schedule. Budugu never grades, resets history, rewrites intervals or moves due dates to make a day look lighter.

**The daily plan is a selection from the queue.** The following rules govern what to show, independently of the interval calculation.

1. Use one local study date across Telegram, Today, the dashboard, calendar and review queries. Store review instants in UTC. Convert the next local midnight to UTC and use an exclusive upper bound. For this installation the day starts at midnight in Asia/Kolkata. The current UTC day rolls over at 05:30 IST, after the intended briefing.
2. Count a card with zero previous reviews as **unseen**, even if its initial due timestamp has passed. Count previously graded cards due by the end of the study day as **reviews due**, including overdue ones. A card in the Learning state may already have been reviewed. Keep the two totals disjoint. Show global totals and label any active filters.
3. Apply explicit pauses and focus preferences. Among eligible reviews, handle due learning and relearning steps first, then oldest due reviews. Rotate sources when urgency is equal. Save the rotation so repeated requests on the same day return the same plan.
4. Fit reviews into the available minutes. Offer a shorter legitimate recall exercise when appropriate. If a full attempt will not fit, explain the time needed and allow a deliberate choice. Do not invent a grade for partial work. A user can stop for the day without grading. Let them log time separately for an interrupted attempt, leaving its review due.
5. Use spare time for unseen cards already in the library. The user may explicitly request one sooner. No fixed percentage, automatic course imports or unsolicited new problems. If unseen work repeatedly gets crowded out, mention that in a morning brief and offer a choice.
6. End when the chosen work is complete or the budget is spent. Do not refill a completed shortlist automatically. Replanning preserves finished items, removes stale ones and respects today's remaining time. Check progress from any device, including reviews started outside Today.

If 60 minutes of work are due and 20 fit, the remaining work stays due. Delaying reviews can reduce recall below the target. Surface sustained overload and let the user change priorities or time. Never disguise that tradeoff by silently changing FSRS.

### Review quality and time

- For coding problems, **explain** means reconstruct the approach and complexity from memory. **Solve** means work through the implementation. Either can earn a rating. Keep full solves available when time permits. Use suitable prompts for other topics.
- Record the mode and the user's rough duration alongside the rating. Use simple taps such as 5, 10, 15, 30 or 45+ minutes, with a way to correct or skip. Respect time spent on an unsuccessful attempt. A skipped duration is unknown. Show the time remaining as an estimate and let the user say “done for today” at any point. A link click or an open tab is never evidence of completion.
- Keep one FSRS history per card. The grade reflects the recall the user actually demonstrated. The app can track which mode was used, but an explanation alone provides no evidence of implementation fluency.
- Start with labeled, configurable ranges by mode. As observations accumulate, prefer recent durations for that card and mode, then similar work from the same source and mode. Keep first attempts separate from repeat reviews. Show a range for the plan and adjust remaining time after each attempt.

## Integration design

The agreements above describe the behavior. The contracts and rollout below are implementation recommendations.

### Baseline verified on 26 December

Both services and the Spaced Sets MCP server are running on the shared VPS. The owner library had 13 topics across three sources, 61 recorded reviews and no duration history. Twelve previously reviewed topics were overdue and one was unseen. Preserve that history during reactivation.

| Component | Existing behavior | Proposed change |
| --- | --- | --- |
| Spaced Sets web app | FSRS, notes, references, per-card links and a browser session for the due queue | Shared Today selection, explicit finish state, review mode and duration taps |
| Spaced Sets API and MCP | Bearer-authenticated API. MCP exposes only `add_card` and `list_recent_cards` | Add structured plan, progress, lookup and edit operations. Reuse the same application logic in the API, MCP and web UI. |
| Budugu worker | Scheduled checks, durable run records and Telegram outbox | Fetch fresh data, send the silent brief, suppress unnecessary check-ins and expire stale messages |
| Hermes in Telegram | Owner conversation and tool dispatch | Understand preferences, one-day overrides, study requests and card changes. Offer a direct `/study` command. |

### Data and delivery

- **One plan per owner and local date.** Store the plan in Spaced Sets so the web app and Budugu read the same selection. Save the ordered card IDs, suggested modes, ranges, budget and revision. Keep user learning preferences there too. Budugu owns delivery times, message deduplication, snoozes and follow-up state. Avoid copying the card library or reading the other service's database.
- **Read and refresh.** The worker calls the authenticated Spaced Sets API directly for routine checks. Return due and unseen totals, selected items, remaining minutes, progress, active session status and authenticated web links. Use the same service for interactive MCP tools. Opening a link should survive login, revalidate ownership and avoid replacing an active review or grading a finished card again.
- **Write safely.** Use a dedicated revocable integration credential scoped to the owner. Preserve other clients when adding it. Resolve cards by stable ID, support search, and apply only requested fields. Use operation IDs for retries and reject stale edits. Explicit requests can create or edit immediately. Present Budugu-initiated changes as drafts for approval. Keep deletion and automatic grading outside the integration.
- **Keep routine work deterministic.** Use the existing worker and Telegram channel. Plain links and text replies are sufficient. Add silent delivery and expiry to study messages, with a unique owner/date/message key. Recheck completion before a delayed send. Expire abandoned sessions so an old browser tab cannot suppress reminders indefinitely.
- **Fail quietly.** If progress cannot be verified, retry inside the delivery window and suppress stale prompts. Never report an unavailable queue as empty. Make the issue visible on `/study`. No extra bot, routine model calls or calendar access is required.

### Build and rollout order

1. **Establish a shared read path.** Compare the deployed code with both repositories, preserve the existing LearnAI work, and back up the database. Extract a single local-day queue query and expose authenticated totals, history and links. Compare read-only results with the dashboard.
2. **Build Today in Spaced Sets.** Add preferences, the daily selection, progress, session expiry and optional duration/mode fields. Keep historical entries valid. Test with a copy of the stale queue and synthetic overloaded days. Make the new view opt-in.
3. **Connect Budugu.** Add setup, `/study`, one-day changes, focus, pause and skip. Preview the brief and check-in without sending. Verify the Telegram links, silent delivery and suppression paths on the owner's instance before enabling the schedule.
4. **Finish conversational editing.** Extend the API and MCP, connect the tools to Hermes, and verify duplicate protection, ambiguous edits and draft approval. Include both the portable integration and the existing VPS deployment without replacing its learned profile.
5. **Pilot and adjust.** After a week, compare estimates with tapped durations by mode, days with at least one attempt, finished plans, unwanted prompts, overdue trends and unseen cards waiting. If the queue keeps growing, offer a change in workload or focus. Rollback starts by disabling study delivery and returning the dashboard to its existing view. Preserve review logs and grades.

### Acceptance checks

- At 05:00 IST, the morning counts and Today selection match the web app across the UTC boundary. A never-reviewed card appears once. The original library yields 12 due and 1 unseen before any new activity.
- On an overloaded day, due steps lead, older reviews follow, and equal-priority sources rotate. A pause, a missed day, a budget change and a plan refresh leave all ungraded FSRS states and due instants unchanged.
- A short explanation and a full solve each accept a deliberate rating against the same card history. Retrying a submission records only one review. Duration changes improve estimates without affecting the grade or interval.
- A completed shortlist stops even with overdue work remaining. A rest day, an exhausted budget, a live session, a skip, a completed plan or unknown progress suppresses the afternoon prompt. A restart cannot replay yesterday's messages.
- A one-day override expires. A temporary focus expires. A pause persists until resumed. The user can intentionally choose an unseen card while reviews are due.
- Repeating a card creation request after a timeout creates one card. Editing notes preserves other fields, references and history. Cross-owner reads and edits fail. A suggestion stays a draft until accepted.

## Design references

- [Py-FSRS scheduler](https://github.com/open-spaced-repetition/py-fsrs#custom-parameters) explains retention targets, learning steps and UTC timestamps. [Anki deck options](https://docs.ankiweb.net/manual/deck-options) separate scheduling, daily limits, new-card admission and display order.
- [Math Academy](https://mathacademy.com/how-it-works) uses focused effort to express a daily goal. Here, minutes account for the difference between explaining a solution and implementing it.
- [RemNote](https://help.remnote.com/en/articles/7970392-flashcard-statistics) brings stale work back gradually. Here, selection limits the visible workload and preserves every due date.
- [Duolingo](https://blog.duolingo.com/hi-its-duo-the-ai-behind-the-meme/) evaluates reminders by whether learners practice. Budugu can start with one progress-aware prompt and measure whether it helps.

## Connect an instance

On the Spaced Sets host, apply the database migrations and issue a credential for the matching account with `flask --app wsgi study-token --username USERNAME`. Store the printed token in a private file. `study-token --username USERNAME --revoke` invalidates that integration credential. The regular Spaced Sets API token remains separate.

Set `BUDUGU_SPACED_SETS_URL` and `BUDUGU_SPACED_SETS_TOKEN_FILE` on the worker, then restart it. A systemd installation can use `LoadCredential=spaced-sets-token:/path/to/credential` in place of the file setting. Refresh the Hermes runtime files and install the Spaced Sets skill. Use `/study setup WEEKDAY WEEKEND` in the owner's Telegram chat to enable study planning and delivery. Use `/study` to preview the current brief.
