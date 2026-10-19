# ADR-012: License documentation under CC BY 4.0 and generated contracts under MIT

- Status: Proposed (needs the author's confirmation)
- Date: 2026-10-17
- Refines: ADR-006

## Context and problem statement

ADR-006 licenses code under MIT and data under CC BY 4.0. It does not say how the
documentation, the proposal PDF or the generated API contracts are licensed. REUSE compliance
needs every file to state a license.

## Decision outcome

These licenses are recorded in `REUSE.toml`:

- **CC BY 4.0:** documentation (`docs/**`, top-level Markdown files) and the proposal.
- **MIT:** contracts generated from code (`docs/api/**`) and tooling metadata.

### Consequences

- Good: prose is reusable with attribution, which is the usual expectation for written work.
- To confirm: whether the course allows publishing the proposal and plans (plan §10, academic
  integrity). If not, move them out of the public tree before release rather than relicensing
  them. As of 2026-10-19 the repository is private and stays so until grades are released, so
  nothing is published before this is confirmed.
