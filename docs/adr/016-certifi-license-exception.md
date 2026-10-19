# ADR-016: Allow certifi (MPL-2.0) as the one named runtime license exception

- Status: Accepted
- Date: 2026-10-18
- Resolves: the certifi note in ADR-013

## Context and problem statement

From build step 4 the pipeline calls Groq, USDA FoodData Central and Kroger over HTTPS, so an
HTTP client becomes a runtime dependency. The security session allows only permissive
licenses for runtime dependencies (`ALLOWED_RUNTIME_LICENSES` in `noxfile.py`).

httpx requires certifi, which packages Mozilla's CA bundle for Python. certifi is licensed
MPL-2.0. The libraries planned for later steps also depend on it: the Hugging Face hub client
that fetches embedding models (step 5) and Streamlit (step 7). With the planned stack, certifi
cannot be kept out of the dependency tree. Either the check allows it or the stack changes.

## Considered options

1. Allow certifi by name, and only certifi.
2. Add MPL-2.0 to the general allowlist.
3. Avoid certifi by using the standard library or urllib3 with the operating system's trust
   store.

## Decision outcome

Option 1.

- The license check skips certifi and separately confirms that certifi's license is still
  MPL-2.0. Any other MPL package, any other copyleft package, or a license change in certifi
  still fails the build.
- certifi is used unmodified and installed from PyPI. The repository never contains a copy,
  and NOTICE already states that runtime dependencies are not redistributed.
- NOTICE names certifi, its license and where to get its source, in the same change that adds
  certifi. This is the prominent label the standard below requires. It also tells anyone who
  receives a built image where the source code is, as MPL-2.0 section 3.2 requires.
- The exception lands in the security session in the same change that makes httpx a runtime
  dependency, in build step 4. Until then certifi is only a development dependency, which the
  license check does not cover.

**Why this is safe.** MPL-2.0 is file-level copyleft. Its obligations cover certifi's own files
and changes to them, not the code that uses them (MPL-2.0 section 3.3, "Larger Work").
NutriCart's code stays MIT.

**Standard followed.** The Apache Software Foundation's third-party license policy puts MPL-2.0
in Category B (weak copyleft). Category B works may be included in binary form when the
inclusion is labelled where users will read it, such as a README or NOTICE.

### Consequences

- Good: the one exception is explicit, named and checked, so it cannot widen silently.
- Good: the project keeps standard HTTP tooling, including httpx's test transport for adapter
  tests.
- Bad: one more NOTICE entry to keep accurate.
- Neutral: certifi updates arrive through Dependabot like any other dependency and pass the
  same check.

Option 2 was rejected because it would admit future MPL packages without review. Option 3 was
rejected because the Hugging Face hub client and Streamlit pull certifi in anyway.

### Revisit when

certifi changes its license, someone proposes a second weak-copyleft package, or a container
image is published. A published image needs the same label inside it.
