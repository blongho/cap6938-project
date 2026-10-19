# Security policy

NutriCart is a research prototype that runs on synthetic data. It still treats security as a
requirement: the intake note and all LLM output are untrusted, secrets come only from the
environment, and the API binds to localhost by default.

## Reporting a vulnerability

Report it privately through **GitHub's private vulnerability reporting** (the Security tab, then
"Report a vulnerability"). Do not open a public issue. Include the affected version or commit,
how to reproduce the problem, and its impact. You should get an answer within seven days.

Do not include real API keys or real personal or health data in a report.

## Supported versions

Only the `master` branch is supported until the first release.

## Scope

These are in scope:

- Prompt injection that changes a safety decision.
- A plan containing a forbidden ingredient that reaches `status="ok"`.
- Secret leakage in logs, traces, error responses or committed fixtures.
- Bypassing the API's limits or error masking.
- Supply-chain issues in the build.
