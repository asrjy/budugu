---
name: source-nutrition
description: Use food labels, USDA FoodData Central, and web sources to calculate calories and macros for meals, including meal photos.
---

# Source-based nutrition

1. Use the owner's edible portions and the matching raw, dry or cooked form. Include oil, dressing and sauces that were eaten. For a known recipe, allocate the batch ingredients by the consumed share of the finished yield. State meaningful assumptions for photos or uncertain portions. Ask one short question when a material uncertainty has no reasonable default.
2. Prefer a readable label or a matching saved version. For recurring foods, search saved food records before external lookup. Batch generic ingredients in `mcp_budugu_lookup_food_nutrition` with `compact: true`, then select the matching `fdc_id` for each. Refresh only when a source needs rechecking. For branded foods and restaurants, use the label or official nutrition for the right market. For Indian dishes without a matching saved recipe, use the Indian Nutrient Databank or another credible local source. Search for the food only and check the preparation, serving basis and values against the cited source.
3. Pass `items` directly to `mcp_budugu_log_meal`. Each item has the consumed `amount` and `unit`, plus an `fdc_id`, a `food_version_id`, or the label/website's `food`, `source` and `reference` as described by the tool. Use the published calories and carbs on the source's basis, and supply fiber only if known. For weight and volume mismatches, use a measured or sourced conversion. The tool calculates the totals, attaches the references and follows the owner's logging preference. Set `preview: true` for a nutrition question without a log request.
4. Use the tool's receipt for totals and sources. If a meaningful ingredient has no matching reference, explain the gap and use the manual estimate path when there is a reasonable basis, or ask for the label or recipe. Leave missing nutrients unknown. Save reusable verified labels and recipes with their serving basis and verification date.
