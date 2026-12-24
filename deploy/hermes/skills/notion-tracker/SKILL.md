---
name: notion-tracker
description: Manage Budugu's Notion tracker, including database views, page content, date toggles, and meal tables.
---

# Notion tracker

Read `mcp_budugu_read_settings` to see the active tracker backend, `notion_layout`, and `tracker_url`. For `notion_layout: page` the worker maintains the daily summary, meal table, notes and weekly summary from the ledger automatically. Use the typed ledger actions for normal logging and read the live blocks to verify. The database layout provides Daily and Entries databases with month views.

Use the typed `log_meal`, `move_entry` and existing tracker actions to change records. The worker synchronizes those records to Notion. Use `notion_read_records(dataset, start, end)` to check the actual live records after sync. The existing monthly Sheets workbook is a historical export when Notion is active.

## Layout and properties

- Start with `notion_show_layout(dataset="daily")` or `dataset="entries"`. It returns actual Notion property names, IDs, view IDs and configuration.
- To reorder or hide table columns, call `notion_arrange_columns` with the view ID and the exact current names of the visible properties in the desired order. Its default applies the same layout to past and future monthly views. Set `all_months=false` for an individual view. Other columns stay available in the data source.
- Use `notion_create_view` or `notion_update_view` to set a table, calendar, board, list, or other supported view, a filter, sort order, or presentation configuration. Notion's create/update-view API supports column widths, visibility, grouping, and other view-specific options. Use actual property IDs from the layout response when constructing configuration. Verify the returned view.
- Add a tracked habit or numeric field through the existing `layout` tracker action so the worker generates the corresponding daily property. For a presentation-only property such as a formula or custom text field, use `notion_update_properties` with a valid Notion data-source property schema.
- Rename a managed property with `{"property-id":{"name":"New name"}}`. To hide a managed property, change a view rather than deleting the underlying field used by the sync. Other field types and feature availability follow the Notion API and the owner's plan.

Perform reasonable requested view and property edits directly, check the actual result, and ask a focused question only if a consequential choice cannot be resolved. The worker maintains its managed record values and leaves custom view settings and presentation properties available for the owner to edit.

## Page content and one-page daily logs

Use `notion_list_blocks` to inspect the live Budugu page. The layout has one date heading, one daily summary table (header plus one data row), and a Notes toggle per date. In managed page mode, the worker creates these sections after ledger changes.

1. Locate and reuse the date heading (`heading_2`, e.g. `Sun, 20 Dec 2026`) before adding any day. The worker may already have created it.
2. With Garmin configured, the daily table contains twelve columns in this order. Calories Intake, Total Burn (kcal), Offset (kcal), Protein (g), Carbs (g), Fat (g), Fiber (g), Steps, Active (kcal), Avg Stress, Avg Resting HR (bpm), Mobility. Offset is intake minus Garmin burn. Without Garmin, the managed page uses Calories Intake, Protein (g), Carbs (g), Fat (g), Fiber (g), Mobility.
3. Use the typed ledger tools for meal and activity edits. Pass `fiber` in grams to `log_meal` when the amount is known. The daily summary sums recorded fiber and leaves the value blank if any meal lacks fiber data. Set the existing Mobility yes/no tracker to Done or Skipped; the worker renders Y or N, with a blank for unreported days. In managed page mode, let the worker update the table and Notes. Older document-style trackers can use `notion_update_block` on the data row with the four nutrition cells in the order intake, protein, carbs, fat; update their Notes meal table including the fiber column after the ledger write. The worker maintains the two new summary fields. Inspect before retrying an interrupted write and verify the live content.

## Page order and new days

The owner wants newest dates first. Both the worker and `notion_append_blocks` now insert a single new date section directly into the correct newest-first position. When a date already exists, reuse its heading and blocks. For other content, use `at_start: true` to prepend or `after_block_id` to insert after a specific block. Keep existing day sections in place when creating new days. The worker places each completed weekly summary between the following Sunday and the preceding Saturday.

## Garmin measurements in the one-page layout

The worker automatically updates the five Garmin cells and recalculates the signed calorie offset in the daily summary table after ledger or Notion block edits and on the nightly and morning schedule. Today's offset uses cumulative intake and burn as of the latest readings. The daily resting heart rate is Garmin's daily resting value in bpm. The owner omitted resting calorie burn and step distance from automatic tracking. If the owner asks about the latest activity totals, fetch the Garmin Personal API directly with `get_connected_api`. For one-page mode, use daily content blocks and the ledger. For database mode, use the database tools.

The worker applies subtle Notion background highlights to the Offset, Steps and Protein cells. A deficit has pale green and a surplus pale red; zero and unknown offsets are uncolored. Steps receive pale green only when the recorded steps meet that date's Garmin `movement.steps.goal`. Protein receives pale green only when the logged grams meet the user's saved protein target. Read the current `protein target` in `read_settings` memory; when the owner changes it, use `apply_action` with `type: memory`, `key: protein target`, and a value like `100 g` so the worker can apply the new target to the tables. Colors update automatically.

## Weekly summary

Keep the automatic `Weekly summary · <Sunday> – <Saturday>` heading and its two-column Weekly target / Value table immediately above its completed week's Saturday and below the following Sunday's daily section. The worker creates it at 00:15 local time on Sunday and refreshes at 08:00 local time, using Hevy workouts, recorded nutrition and Garmin daily step goals. It counts only days with readings or logs in each target denominator. It also updates affected completed weeks after tracked changes. The Active rest days row awaits the owner's rule; do not infer the rule. When the owner supplies the logic, remember it and use the actual logs to fill that row. The worker preserves a completed Active rest days value.

## Canonical managed projection

When read_settings reports notion_layout=page, the worker owns daily summary rows, managed meal tables and the Activity and notes paragraph. Use typed ledger actions for meals, habits, notes and corrections and let the worker render them. Earlier direct meal-table or summary-write instructions apply only to legacy layouts. Preserve arbitrary owner content outside the managed blocks. If projection_conflicts reports a mismatch, show the owner the specific values and resolve it only according to their choice. A weekly calorie deficit or surplus uses completed nutrition days with recorded burn. Active rest is calculated by the worker from no workout and either mobility completed or the day's Garmin step goal reached.
