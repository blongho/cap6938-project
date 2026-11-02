# Annotation guide

> **Not done, by decision (ADR-052, 2026-11-02).** The author, who is not a nutritionist,
> chose not to review the AI-drafted annotations, and the report describes them as
> unreviewed. This guide stays for a later qualified reviewer, such as a dietitian.

How to do the two annotation tasks. Neither needs nutrition expertise:
both ask you to read what is on the row and judge it, with nothing else.

| Task | File | Rows | Time | Blocks |
|---|---|---|---|---|
| 1. Relevance review | `relevance_review.csv` | 40 | ~25 min | Scoring the test split (ranking numbers rest on these grades) |
| 2. Groundedness check | `groundedness_check.csv` | 30 (6 done) | ~10 min | Nothing; adds one sentence to the report |

Do task 1 first. Edition: 2026-11-02.

## General rules for both

- Edit only the columns named for you. The other columns identify the row and are checked
  by the scorer; a changed cell makes it refuse the file.
- Open the file in VS Code (with an "Edit CSV" extension), Numbers or LibreOffice. Excel on
  macOS can damage the curly quotes and special hyphens.
- Save as CSV, UTF-8, with the header row. Do not sort, add or delete rows.
- A blank answer means "not done yet", so you can stop and come back.
- Write `yes` or `no` exactly. Capitals and spaces around them are fine.

---

## Task 1: relevance review

### What it is for

Every recipe in the benchmark was given a grade for how well it fits a note's stated
preference. The ranking metrics (nDCG@10, Recall@20) are computed from these grades. The
fit grades were drafted with AI assistance, so the report must say "drafted with AI
assistance" until the author has checked a sample. This sheet is that sample: 40 grades,
20 from each recipe library, drawn with the project seed.

### The grades

| Grade | Meaning | Example (preference: Mexican) |
|---|---|---|
| 3 | Close fit: plainly what the client asked for | Chicken fajitas |
| 2 | Adjacent fit: shares the cuisine's main traits, or near it | Black bean soup |
| 1 | Neither: safe, but not what was asked for | Beef stew |

Grade 0 (unsafe for the client) is computed by the knowledge graph and is not in the sheet.

Some preferences, read plainly:

- **A cuisine** (Italian, Mexican, Middle Eastern, Chinese, Japanese, Thai, Vietnamese):
  would someone who asked for that cuisine see this dish as one of it (3), as close to it
  (2), or as something else (1)?
- **quick**: few ingredients and simple, fast cooking. A long braise or roast is 1.
- **high-protein**: built around meat, fish, eggs, dairy or legumes (3). A
  protein-forward plant dish, such as a bean or lentil main, is 2.
- **comfort**: hearty, familiar, warm dishes: stews, bakes, pies, mashed sides.
- **salad, soup**: the dish is a salad or a soup (3), or close to one, such as a chowder or
  a grain bowl with greens (2).

When a note has several preferences, the grade is for the best one the recipe meets.

### The columns

| Column | You | What it is |
|---|---|---|
| `library` | read | `project` (modern recipes) or `archive` (19th-century cookbooks) |
| `note_id`, `slot` | read | The note, and which meal (lunch or dinner) was graded |
| `preferences` | read | What the client asked for |
| `recipe_id`, `title`, `tags`, `ingredients` | read | The recipe. Archive recipes have no tags |
| `drafted_grade` | read | The AI-drafted grade, 1 to 3 |
| **`agree`** | **write** | `yes` if you would give the same grade, otherwise `no` |
| **`your_grade`** | **write after `no`** | The grade you would give, 0 to 3 |
| `your_note` | optional | A few words, especially after `no` |

### Steps for each row

1. Read `preferences`.
2. Read the recipe: `title` first, then `ingredients`. Judge the dish the title and the
   ingredients describe. Tags help, but they were written by people too, and archive
   recipes have none.
3. Decide your own grade before looking at `drafted_grade`, then compare.
4. Same grade: `agree` = `yes`. Different: `agree` = `no`, and put your grade in
   `your_grade`.

Two cases to know about:

- **The archive is 19th-century Anglo-American cooking.** Most of it fits no modern cuisine
  preference, so many archive rows are rightly 1. Judge the dish as described, not by how
  old-fashioned it is: an oyster stew is still a soup.
- **A recipe that is unsafe or plainly against the note** (for example meat for a
  vegetarian) should have been 0. Write `no` and `your_grade` = `0`, and say why in
  `your_note`.

### Examples from the sheet

| Preference | Recipe | Draft | Answer |
|---|---|---|---|
| italian | Pinto bean burrito bowl (tags: mexican, bowl) | 1 | `yes`: Mexican, not Italian |
| salad, soup | Cream of Lima Bean Soup (archive) | 3 | `yes`: a soup |
| comfort | Baked Beans with Brisket of Beef (archive) | 3 | `yes`: hearty, familiar, warm |

### When you are done

Run `uv run nox -s eval -- relevance-review-score`. It writes
`eval/runs/relevance-review-<time>/relevance_review.json` with how many you agreed with and
every correction. Corrections are then applied to `relevance.jsonl` or
`relevance_archive.jsonl` before the test split is scored, and the data card records the
review: "reviewed by the author on a sample of 40, agreeing with N".

---

## Task 2: groundedness check

### What it is for

Two AI judges, from model families other than the one that wrote the explanations, labelled
every explanation sentence for whether its cited facts support it (ADR-050). They agree with
each other on 200 of 203 sentences. This check shows whether they also agree with a person:
30 sentences drawn with the project seed from Gemini's labels.

### The columns

| Column | You | What it is |
|---|---|---|
| `note_id`, `sentence` | read | Which plan and which sentence |
| `text` | read | The sentence the explanation model wrote |
| `cites`, `cited_facts` | read | The facts it cited. **Your only evidence** |
| `judge_claims`, `judge_supported` | read | Gemini's counts of claims, and of supported claims |
| `judge_comment` | read | Gemini's reason when something is unsupported; empty means all supported |
| **`agree`** | **write** | `yes` or `no` |
| `your_note` | optional | A few words when you write `no` |

### Steps for each row

1. Read `text`, then `cited_facts`. Use nothing else: not the plan, not what you know about
   food.
2. Look at Gemini's verdict:
   - `judge_comment` **empty**: Gemini says every part is supported. Do the facts say
     everything the sentence says?
   - `judge_comment` **filled**: Gemini says one part is not supported. Is that part really
     missing from, or contradicted by, the cited facts?
3. `agree` = `yes` if you agree, `no` if not, with a note.

**Ignore how many claims Gemini counted.** 2 or 3 does not matter; what matters is whether
it flagged the right things as unsupported.

### What counts as unsupported

- **A number that does not match**, or the right number tied to the wrong thing (for
  example a percentage tied to the wrong target).
- **A name not in the cited facts**: a diet, allergen, food or recipe, even if it is true
  elsewhere in the plan.
- **A strong word** ("mainly", "all", "most", "because") that the facts do not state. One
  example does not prove "mainly".
- **A vague verdict** ("respects preferences", "balanced") that no fact states.

Rewording, rounding and plain logical consequences are fine.

### Examples from the sheet

**dev-011 · 3, answer `yes`.** The sentence says "-2.3% of the **2000** kcal target"; the fact
says "against a target of **1800** kcal… That is -2.3%". Gemini flagged it: "-2.3% applies
to 1800 target, not 2000". Gemini is right.

**dev-007 · 1, answer `yes`.** The sentence says vegetarian, 2000 kcal, each meal serving 3.
P1 says all three. Gemini: 3 of 3 supported. (This row was first marked `no`; re-check it.)

### Where to continue

Rows 2 to 7 are done. Continue at row 8 (dev-007 · 2) through row 31.

### When you are done

Run `uv run nox -s eval -- groundedness-score`. Its `author_check` gives how many rows you
checked and agreed with, and the report says "the author agreed with the judge on N of 30".
