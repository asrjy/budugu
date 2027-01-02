# Deniki and Budugu

Deniki owns the expense ledger. The phone can record, edit, trash and restore expenses offline. Budugu keeps a copy of individual expenses starting on the calendar day of the first pairing, in Budugu's configured time zone. The copy includes amounts in paise, payees, dates, source and category names, notes and tags. Transfers stay in Deniki.

## Daily workflow

- Ask Budugu “What did I spend today?” or use `/deniki today`, `yesterday`, `week`, `month` or a date. Budugu shows when the phone last synced.
- Enable the Telegram reminder with `/deniki remind 21:00`, using your preferred local time. Budugu waits for a same-day sync at or after that time and prompts once if there are zero expenses and no expense for today waiting to be saved. An offline phone, a missing sync or an old sync gives Budugu insufficient information. Use `/deniki remind off` to pause it.
- Say “I spent 89 at Ratnadeep for groceries.” Budugu extracts ₹89, the payee, and the purpose as a note. Telegram shows the category picker because the message lacks a category label. The source picker follows and puts Deniki's default first when set. Budugu queues the expense after both choices are set and you tap **Save to Deniki**.
- Say “I spent 89 at Ratnadeep, category Groceries, paid with Cash” to supply both fields upfront. The worker checks those labels against Deniki. The picker buttons run without AI. For a new category, tap **New category…**, reply to the draft card with its name, then save. Deniki 2.3 creates the category and saves the expense in one transaction.
- A case-insensitive payee match reuses Deniki's spelling. A close spelling such as “Ratandeep” opens a review card with **Ratnadeep** and **Keep typed name**. A payment with the same resolved payee, amount and date already logged or queued offers **Save another**. Repeated presses on a single card queue it once.
- Include tags in the sentence, such as “tag it Work and Reimbursable,” or say “review before saving” and use **Tags** to toggle existing tags. Budugu asks before creating an unfamiliar tag. The card also lets you change source or category, save, or cancel. Deniki 2.2 is required for Telegram tag writes.
- After the expense is queued, its recap shows the category, source, and tags. The next successful phone sync saves it and sends a separate confirmation. Deniki's validation still applies if a source, category, or tag is retired while a request is queued.

## Connect

1. Set `BUDUGU_DENIKI_PORT=18774` on the Budugu worker. Proxy only the two Deniki endpoints over HTTPS. For example, add this inside the existing Caddy site block.

   ```caddy
   @deniki path /v1/deniki/pair /v1/deniki/sync
   handle @deniki {
       reverse_proxy 127.0.0.1:18774
   }
   ```

2. Restart the Budugu worker. In Hermes mode refresh the bundled adapter and profile using the same deployment procedure as other tool changes.
3. Use an in-place Deniki update signed as the currently installed app. Open **Settings → Budugu**, send `/deniki pair` to Budugu, and enter the HTTPS origin and the code in Deniki. The pairing code expires in ten minutes.
4. Open **Settings → Budugu → Sync now** for an immediate check. Android schedules other syncs after ledger changes, on app open, and periodically when online.

The endpoint is bound to loopback behind the HTTPS proxy. A dedicated device credential authenticates sync, and the Android app stores it in private storage excluded from backup. Reconnecting the same ledger preserves its original coverage date. Deniki 2.2 sends existing payee names for spelling suggestions, including names from older entries. Expense dates, amounts, categories, tags and notes are copied from the pairing day onward. Use `/deniki disconnect` to revoke endpoint access and **Disconnect** in Deniki to stop its local jobs. The Budugu state database and its backups contain the synced records.

## Verification

A retry after a phone save must produce one expense and one confirmation. Phone edits, Trash, and restore must reach Budugu as changes to the same record. The first sync includes expenses from the pairing date and excludes earlier dates. The reminder stays silent if the phone has no qualifying sync, if an expense was recorded, or if today's request is still queued. Test pairing and both directions on Android with a separate test ledger before connecting a live instance.
