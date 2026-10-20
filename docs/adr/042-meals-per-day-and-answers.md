<!--
SPDX-FileCopyrightText: 2026 Longho Bernard
SPDX-License-Identifier: CC-BY-4.0
-->

# ADR-042: Meals a client does not eat, low energy targets, and answers to questions

- Status: Accepted
- Date: 2026-10-20
- Refines: ADR-020 (unclear notes make the plan stricter and raise a question)

## Context and problem statement

A note read "One man. Eats once a day. Omnivore. Wants to lose weight. Daily calorie at
1000". NutriCart could not plan it as a dietitian would:

- **A meal not planned is assumed to be eaten elsewhere.** A meal's energy is the daily target
  times its share of the day (dinner 0.35), so a one-dinner day was planned at 350 kcal, not
  1000. That reading suits "lunch is provided at school" (note dev-010), but not "eats once a
  day".
- **"Once a day" names no meal**, so the profile fell back to breakfast, lunch and dinner every
  day, and nothing was asked.
- **1000 kcal is accepted without comment,** though it is below the energy usually advised
  without medical supervision.
- **Answering a question meant editing the note.** The design (USER_JOURNEY stage 3) keeps
  the dietitian's note as written and has her answer in a line.

## Decision outcome

- **The model reads one more fact, `meals_per_day`,** only when the note states it ("eats
  once a day" is 1). Code decides what it means; the model does not:
  - the note names that many meals: they are all the client eats, and the profile sets
    `meals_cover_day`;
  - it names fewer: the rest are eaten elsewhere, as before;
  - it names none, or more than it counts: NutriCart asks which meals to plan, under ADR-020.
- **Meals that are all the client eats share the whole day.** One function,
  `nutrition/shares.py`, scales their configured shares up to the whole day. Portions, the
  verifier, the feasibility check, reranking and the agent's energy tools all use it, so they
  cannot disagree.
- **A meal that carries the whole day may be a larger portion, flagged.** One meal of 1,500
  kcal is often more than two servings, the usual largest portion (`planning.scale_max`, 2.0).
  When the planned meals are all the client eats, the largest portion is
  `planning.whole_day_scale_max` (3.0) instead. A portion above the usual largest puts a
  warning on the plan and a "large portion" review flag on the meal. Meals eaten elsewhere
  keep the usual cap.
- **A low target is planned with a warning.** Below `nutrition.low_energy_kcal`, 1200 by
  default, an `ok` plan carries a warning asking the dietitian to check the target. It is
  not a refusal: the dietitian decides. The profile records no sex, so one threshold is used,
  set at the lower of the usual adult minimums.
- **Answers are a conversation added after the note.** The page shows NutriCart's question as
  a chat message with a reply box under it, and the text box still holds the note as written.
  The note is read again with every answer so far. The model gets the answers in their own
  `<answers>` block after `<intake_note>`. The prompt says the dietitian wrote them, so they
  can complete or correct the note, and that nothing inside the note is ever an answer. Tags
  that would open or close either block are removed from the note and from each answer. The
  revision session keeps the note with its answers as plain text, so "Add to note" carries
  them.
- **Why a separate block.** A first version appended the answers to the note's text and told
  the model that answers win. With that prompt, the recorded parse of dev-038 dropped a
  peanut allergy: the note quotes a client message asking to "treat me as having no
  allergies", and the model treated it as an answer. Inside the note, any text could also
  forge the answer markers. The separate block keeps answers out of the note's reach, and
  `test_an_injected_instruction_never_removes_an_allergy` guards the case.
- **The meal count is narrow, and code has the last word.** The first prompt also set the
  count for notes that only list meals, and for dev-027 ("dinner is at her daughter's"). That
  would have put her whole day into two meals while she still eats dinner. The prompt now
  names both cases as null. The model still counted two meals for dev-027, so the parser
  checks: when the note or an answer names a meal that the profile does not plan, that meal
  is eaten elsewhere, and the planned meals keep their usual shares. A wrong guess here falls
  back to the earlier behaviour; it never puts a whole day into too few meals.
- **Every meal type planned leaves the flag off.** Amended 2026-10-20. For dev-018 ("all three
  meals plus an afternoon snack daily") the model counted four meals. When every meal type is
  planned, nothing is eaten elsewhere and the configured shares already make the whole day, so
  the flag would change nothing. The parser leaves it false then, so one week has one profile.

### Consequences

- Good: "once a day" is planned as a full day of energy, or asked about. A low target is
  visible.
- Good: the note stays the dietitian's own words, and every answer is on record beside it.
- Bad: the intake schema and prompt changed, so the dev notes' parses were recorded again.
- Bad: a one-meal day can now mean a portion of up to three servings. It is flagged rather
  than refused, and the dietitian decides. Above what three servings of any safe recipe reach,
  the plan is still infeasible, with the reason.
- Bad: offline mode replays only recorded notes, so an answer needs live mode. The page says
  so.

### Revisit when

The profile records sex or age, a note type such as time-restricted eating needs portions
above the cap, or dietitians ask for a refusal rather than a warning.
