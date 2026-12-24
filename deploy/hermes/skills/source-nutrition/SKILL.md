---
name: source-nutrition
description: Use food labels, USDA FoodData Central, and web sources to calculate calories and macros for meals, including meal photos.
---

# Source-based nutrition

1. Identify the foods and portions from the owner's text and photo. Use quantities they give. A readable package label or nutrition figures supplied by the owner are valid sources. Read the serving size and check whether the figures are per serving, per 100 g, or per 100 ml.
2. For generic ingredients, call `mcp_budugu_lookup_food_nutrition`. Match the preparation and form, including cooked versus dry. For brands and restaurants, call `mcp_budugu_search_web` and prefer the exact manufacturer label or official restaurant data for the right market. For Indian dishes, look for a matching recipe at the Indian Nutrient Databank or another credible nutrition database. For a homemade dish with known ingredients, look up each material ingredient, including oils or sauces, and divide by the served fraction when appropriate.
3. Search for the food or product only. Omit the owner's name, conversation, and unrelated private details. Limit web searches to the components that materially change the estimate. Check the cited label or excerpts for the values and units you plan to use. If a source lacks macros or the preparation differs, look for a better match or qualify the estimate and say what is missing. When sources are unavailable, say which figures are unsourced or ask for the label or recipe. Never invent a source or treat a missing nutrient as zero.
4. Call `mcp_budugu_calculate_portions` with each reference's kcal, protein, carbs, fat, dietary fiber when available, reference amount, and the portion amount in the same unit. Use actual fiber grams when known, including explicitly recorded zero; leave unknown fiber blank. If the photo does not give a reliable weight, state the portion assumption. Ask one short question first when the difference would materially affect the result and you cannot make a reasonable assumption.
5. Give the approximate totals and a short link to the actual source or identify the package label. Apply the owner's meal logging preference through the budugu-tracker skill when they are reporting a meal. A request for nutrition information alone is a preview.

For a familiar food, search the saved food library before paid web research. Scale a verified reference with estimate_saved_food, and retain the exact reference version and source details in log_meal. Save useful verified recipes or product references with their units and verification date. A changed recipe creates a new version. For USDA references, the lookup tool has a persistent cache; request refresh only when the source needs rechecking.
