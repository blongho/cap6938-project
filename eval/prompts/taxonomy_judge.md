<!--
SPDX-FileCopyrightText: 2026 Longho Bernard
SPDX-License-Identifier: CC-BY-4.0
-->

# Failure taxonomy judge prompt

The prompt each judge model is given, with a taxonomy run's `sheet.csv` uploaded, to fill in
`category` and `comment` on the rows the rules left open (ADR-053). Its returned file is
saved beside the sheet as `taxonomy_<judge>.csv` and scored with `uv run nox -s eval --
taxonomy-score --split <split>`. Use a judge from a model family other than the planner's
parser, at temperature 0 where the interface allows it. The judges are Gemini 3.1 Pro
(`taxonomy_gemini.csv`) and Claude Opus 5.5 at medium effort (`taxonomy_claude.csv`), as for
groundedness (ADR-050).

## Prompt

````text
You will fill in the labelling columns of a CSV file I have uploaded: sheet.csv. Each row is one failure of a meal-planning system for dietitians. You name the earliest step of the system that went wrong.

This is a READING task, not a nutrition task. Never use your own knowledge of food, nutrition or health to decide what the client should have received. Judge each row ONLY from the text in its own cells.

## How the system works, in order
1. parse: an AI model reads the free-text intake note into a profile (diet, allergies, excluded foods, energy target, meals, household size, preferences).
2. clarification: if the note is unclear or contradictory, the system asks one question instead of planning.
3. retrieval: it finds candidate recipes for each meal and removes unsafe ones.
4. safety: a knowledge graph rejects any recipe that breaks an allergy, the diet or an exclusion.
5. nutrition: it chooses a week of recipes and portions, and checks energy and macronutrients against targets.
6. shopping: it builds the shopping list.
7. agent: in a conversation, it revises the plan from the dietitian's requests.
Every sampled note can be planned: the recipe library holds enough recipes that the client's correct profile allows for each meal.

## The file
Columns: run_id, kind, case_id, attempt, outcome, error_code, symptoms, trace_id, note, profile_errors, details, rule, category, comment
- run_id, kind (note or conversation), case_id, attempt, trace_id: identify the row.
- outcome: planned, asked (a question instead of a plan), infeasible (no plan met the targets) or error.
- error_code: the system's error code, if any.
- symptoms: what the scorer found wrong, judged against the correct (gold) profile.
- note: the intake note the system read.
- profile_errors: profile fields the system read differently from the gold profile. Empty means the profile was read correctly or there is nothing to compare.
- details: the system's own reasons for its question, infeasible week or error.
- rule: a category already given by fixed rules.
- category, comment: empty. You fill these.
Change nothing except category and comment. Some cells span several lines; keep them intact.

## Which rows to label
- If `rule` is filled, leave category and comment EMPTY. Do not label that row.
- If `rule` is empty, write exactly one category and a comment.

## The categories (column `category`)
Write one of these words exactly:
- parse: the profile misread the note.
- clarification: a question was asked where the note could be planned, or none where it could not.
- retrieval: too few safe candidate recipes, or too alike, were found for the week. Typical details: "Too few safe recipes are left", "Only N safe dinner recipes".
- safety: a planned meal broke an allergy, the diet or an exclusion, or used a food the knowledge graph does not know.
- nutrition: the week stayed outside the energy or macronutrient tolerance. Typical details: "cannot meet the nutrition targets", followed by the targets missed.
- shopping: the shopping list missed or misweighed an item.
- agent: in a conversation, a revision turn chose the wrong action or scope.
- provider: an external service call failed, or a recorded reply was missing.
- library: the note is fine, but the recipes cannot serve its structure, for example a single meal a day that must carry the whole day's energy, so no portioning can reach the target. Use it only when the note itself shows such a structure.
- other: none of these fits. Say why in the comment.

## Rules
1. Name the EARLIEST step that went wrong. A later symptom caused by an earlier step belongs to the earlier step.
2. Base the choice on `details` and `symptoms` first, then `note`. Quote or name the words you relied on.
3. Choose between nutrition and library only from the note's own structure (meals per day, servings, a very low or high energy target). If the note shows nothing unusual, choose nutrition.
4. A conversation row with an error_code: choose the step its code or details point to; if they say nothing, choose agent.
5. When unsure, choose the best fit and say in the comment what makes you unsure. Do not leave a row empty.

## Comment (column `comment`)
At most 20 words: the evidence for the category, such as "details: protein -21%, carbohydrate +15%; three meals a day".

## Examples
1. outcome infeasible, profile_errors empty, details "The safe recipes available cannot meet the nutrition targets this week. Average day: protein 57.1 g against a target of 72.0 g (-21%)...", note asks for three meals a day.
   -> category nutrition, comment "details: protein -21% and carbohydrate +15% missed; three meals a day, nothing unusual"
2. outcome infeasible, details "Only 3 safe dinner recipes for 7 dinners".
   -> category retrieval, comment "details: only 3 safe dinner recipes for 7 dinners"
3. outcome infeasible, details "cannot meet the nutrition targets... energy -30%", note: "Eats dinner only. 2200 kcal/day."
   -> category library, comment "one meal must carry 2200 kcal; details: energy -30%"
4. kind conversation, error_code INFEASIBLE_PLAN, symptoms "failed check: excluded", details empty.
   -> category agent, comment "the revision could not re-plan after an exclusion; nothing points earlier"

## How to work
- Label every row yourself by reading it. You may use code only to read and write the file, never to decide categories.
- Do not skip, merge, reorder, add or delete rows.

## What to return
Return the completed file as a downloadable CSV named taxonomy_labelled.csv: UTF-8, same header, same rows in the same order, with category and comment filled on the rows whose rule is empty. Then report on one line: the number of rows you labelled, and the count per category.

If you cannot return a file, instead output ONLY CSV text with this header and one line per row, in order:
case_id,attempt,category,comment
Leave category and comment empty on rows with a rule. Put comment in double quotes.
````
