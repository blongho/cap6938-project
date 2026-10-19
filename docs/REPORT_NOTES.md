# Notes for the final report

> **Notes.** These are findings to cite in the final report, each dated and with its
> evidence. They record what was observed. Decisions are in the [ADR log](adr/README.md) and
> build status is in [`STATUS.md`](STATUS.md). Add an entry when a finding comes up, rather
> than reconstructing it at writing time.

## RecipeNLG could not serve as a reproducible evaluation corpus

- Observed: 2026-10-19
- Decision: [ADR-023](adr/023-archive-evaluation-library.md)
- Report section: data, and limitations

RecipeNLG (Bień et al., INLG 2020) is the established modern recipe corpus. Two problems
rule it out for an evaluation that others must be able to reproduce.

**License.** Its terms allow non-commercial research and teaching use only. Access is
granted on request, and the data may be shared only with people who accept the same terms.
The project's evaluation replays from committed recipes, vectors and recorded model replies,
and none of those may contain RecipeNLG text. Others would have to obtain the data
themselves, and the exact replay would break.

**Distribution.** As of 2026-10-19, at <https://github.com/Glorf/recipenlg/issues>:

| Issue | Opened | What it reports | Answered |
|---|---|---|---|
| [#8](https://github.com/Glorf/recipenlg/issues/8) | 2026-09-21 | The dataset download at <https://recipenlg.cs.put.poznan.pl> has returned "Internal Server Error" for several weeks. The authors of an EMNLP 2026 paper (arXiv 2609.01246) say their readers cannot rebuild the RecipeNLG subset that paper evaluated on. | No |
| [#6](https://github.com/Glorf/recipenlg/issues/6) | 2022-06-22 | There is no official train/validation/test split. It is unclear whether Recipe1M's validation and test recipes leak into RecipeNLG. | No |
| [#7](https://github.com/Glorf/recipenlg/issues/7) | 2025-03-01 | The published NER model does not load in current spaCy. | No |

The repository's last push was on 2022-03-07. The landing page loaded on 2026-10-19, but
the download sits behind a license form that was not submitted. The error in #8 was
therefore not reproduced first-hand. The report should cite the issue rather than claim the
outage was observed.

**Point for the report.** A corpus that is restricted and whose availability depends on a
single university server cannot carry results that others are meant to reproduce. #8 is a
published example of that failure. The project therefore evaluates on two libraries:

- its own project-written recipes;
- a pinned import from open-recipe-archive (Unlicense, public-domain cookbooks).

The trade-off belongs in the limitations section: archive results are historical recipes
and cannot be compared with results published on RecipeNLG.

**Before submission.** Re-check the three issues and the download, and update the dates
above. Confirm the arXiv number and title of the paper cited in #8 before citing it
directly.
