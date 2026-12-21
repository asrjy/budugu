---
name: workbook-design
description: Preview, apply, and restore designs for Budugu's monthly Google Sheets tracker.
---

Use `mcp_budugu_workbook_layout` when the owner asks to redesign their workbook, change column order, add daily goals, or change the color theme. It uses the workbook's existing Google access. An example link is a design reference. Use the available web tools to understand unfamiliar reference designs.

1. Call `show` to see the active layout and copy its settings when the owner only asks to change part of it. For the horizontal nutrition and cost layout, propose `daily_columns`. For the original vertical activity log, use `{"style":"compact"}`.
2. A daily layout accepts `style: daily_columns`, `title`, `columns` in the requested order (any of `kcal`, `protein`, `carbs`, `fat`, `price_inr`), `theme` (`green`, `blue`, `purple`, or `slate`), and optional `goals` (`start_weight`, `goal_weight`, `calories`, `protein`; numeric). The worker includes a food column, daily totals, remaining calories and protein when goals are set, workouts, habits, and daily notes. Record dated weigh-ins separately using a numeric Weight (kg) tracker.
3. Call `preview` with the proposed layout and sample month. Summarize the actual sample, including the order of columns, example entries, and goals. Show the draft ID and ask for explicit approval of that preview. The owner's request to design the sheet starts a preview. If overlap is reported, say which tab has cells in the way and wait for guidance.
4. After the owner approves the specific preview in a later message, call `apply` with its draft ID. Month tabs refresh asynchronously. Use `show` for pending months and `inspect_workbook` to verify live cells. To revert, preview the previous layout from `show`, then apply on approval.
5. When logging or correcting a meal, include `price_inr` when the owner has provided a cost or asked you to estimate it. Set `price_estimated: true` for approximate values and `price_inr: 0` for free meals. Previously logged meals without a price display a blank. Apply the normal meal logging preference.
