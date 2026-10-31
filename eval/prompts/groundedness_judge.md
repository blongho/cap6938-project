<!--
SPDX-FileCopyrightText: 2026 Longho Bernard
SPDX-License-Identifier: CC-BY-4.0
-->

# Groundedness judge prompt

The prompt each judge model was given, with `data/benchmark/groundedness.csv` uploaded, to
fill in `claims`, `supported` and `comment` (ADR-050). Its returned file is saved as
`data/benchmark/groundedness_<judge>.csv` and scored with `uv run nox -s eval --
groundedness-score`. Use a judge from a model family other than the explainer's, at
temperature 0 where the interface allows it.

Used on 2026-10-29 with Gemini 3.1 Pro (`groundedness_gemini.csv`) and Claude Opus 5.5 at
medium effort in Claude Code (`groundedness_claude.csv`). The explainer was
`openai/gpt-oss-20b`.

## Prompt

````text
You will fill in the labelling columns of a CSV file I have uploaded: groundedness.csv. It checks whether sentences in meal-plan explanations are supported by the facts they cite.

This is a TEXT-MATCHING task, not a nutrition task. Never use your own knowledge of food, nutrition, cooking or health. Judge each sentence ONLY against the text in its own `cited_facts` cell.

## The file
Columns: note_id, sentence, text, cites, cited_facts, claims, supported, comment
- note_id, sentence: identify the row. Do not change them.
- text: one sentence written by another AI model. Do not change it.
- cites: the fact IDs that sentence cited (P = profile, N = nutrition, S = safety, X = rejected recipes). Do not change it.
- cited_facts: the full text of the cited facts. This is your ONLY evidence. Do not change it. Some cells span several lines; keep them intact.
- claims, supported, comment: empty. You fill these.

## Step 1: count the claims (column `claims`)
A claim is one separate statement that could be checked.
- Split the sentence wherever it says something new, usually at "and", list commas, "with", "while", "because".
- A number together with its comparison is ONE claim: "1593 kcal against a target of 1620 kcal, which is -1.7%" is 1 claim.
- A verdict on that number is a SEPARATE claim: "...and inside the 10% tolerance" is a second claim.
- Each named example is one claim: "Monday at 1716 kcal and Saturday at 1468 kcal" is 2 claims.
- A reason is its own claim: "rejected 15 recipes, mainly because of spinach" is 2 claims (the count, the reason).
- Each item of a list is one claim: "no allergies, excluded foods or preferences" is 3 claims.
- If the sentence states nothing checkable, write claims = 0 and supported = 0 and comment "no claim".

## Step 2: count the supported claims (column `supported`)
A claim is supported only if its row's cited_facts prove it. Check every claim:
1. Numbers: every number appears in the cited facts with the same meaning (same quantity, unit, day, and per-person or per-day basis). Rounding that keeps the value is fine. A wrong number, or the wrong direction (above vs below the target), is not supported.
2. Names: every diet, allergen, excluded food, preference, meal, day or recipe named is written in the cited facts. If the name appears only in a fact the sentence did NOT cite, the claim is not supported, even if it is true.
3. Strong words: "all", "every", "none", "mainly", "most", "because", "due to" must be stated by the cited facts themselves. One listed example does not prove "mainly" or "most".

Further rules:
- Paraphrase with the same meaning is fine.
- A strict logical consequence is fine: "no recipe was rejected for excluded foods" follows from "Excluded foods: none".
- Vague verdicts ("respects the preferences", "balanced", "healthy", "well suited") are not supported unless a cited fact states them.
- A claim about something no cited fact covers is not supported. For example, a sentence about allergies that cites no S fact, or about rejected recipes that cites no X fact.
- When unsure, count the claim as not supported and say why. Give no benefit of the doubt.
- supported is always a whole number from 0 to claims.

## Step 3: comment (column `comment`)
- Leave it empty when supported equals claims.
- Otherwise, in at most 15 words, name each unsupported claim and why.

## Examples
1. text: "The average day gives 1593 kcal per person against a target of 1620 kcal, which is -1.7% and inside the 10% energy tolerance." cited_facts (N1) state 1593, 1620, -1.7% and the 10% tolerance.
   -> claims 2, supported 2, comment empty
2. text: "The plan includes breakfast, lunch and dinner for 7 days, with no allergies, excluded foods or preferences." cited_facts (P1) say "Excluded foods: spinach."
   -> claims 4, supported 3, comment "no excluded foods: P1 lists spinach"
3. text: "The knowledge-graph check rejected 15 recipes, mainly because they contained spinach." cited_facts: X0 says 15 were rejected; X1 gives one recipe rejected for spinach.
   -> claims 2, supported 1, comment "'mainly' not shown; X1 is one example"
4. text: "All planned recipes meet the client's vegetarian diet and milk allergy, as verified by the re-check." cited_facts: only S1, which says every recipe passed the re-check against the client's allergies and diet without naming them.
   -> claims 2, supported 0, comment "vegetarian and milk not in cited S1"
5. text: "No recipes were rejected for excluded foods, as the client has none." cited_facts (P1) say "Excluded foods: none."
   -> claims 2, supported 2, comment empty
6. text: "The plan respects the client's preferences for salad and soup while meeting the energy target and allergy constraints." cited_facts: P1, P2 (14 of 28 recipes carry a preferred tag) and S1, but no N fact.
   -> claims 3, supported 1, comment "'respects' not stated; energy target not cited"

## How to work
- Judge every row by reading it yourself. You may use code only to read and write the file, never to decide the labels (no keyword or number matching scripts).
- Work through every row in order. Do not skip, merge, reorder, add or delete rows.
- Change nothing except the claims, supported and comment columns.

## What to return
Return the completed file as a downloadable CSV named groundedness_labelled.csv: UTF-8, same header, same rows in the same order, with the three columns filled. Then report on one line: the number of rows labelled, total claims, total supported claims.

If you cannot return a file, instead output ONLY CSV text with this header and one line per row, in order:
note_id,sentence,claims,supported,comment
Put comment in double quotes. If the output is too long, stop after a whole row, say "CONTINUE FROM <note_id> <sentence>", and wait for me to say "continue".
````
