# ADR-011: Layered YAML configuration with environment overrides and env-only secrets

- Status: Accepted
- Date: 2026-10-17

## Context and problem statement

The project needs one place for every default (plan §13.2). It needs mode profiles and
ablation files that hold overrides only. Every tunable must be overridable from the
environment without a code change. Secrets must never sit in a file under version control.

## Decision outcome

`config.load_settings()` merges these layers, lowest precedence first:

1. `config/base.yaml`, which holds every default.
2. `config/profiles/<mode>.yaml`.
3. Override files passed by the caller, such as ablation configs.
4. `<root>/.env`, which is gitignored and optional.
5. The process environment, as `NUTRICART_<SECTION>__<FIELD>`.
6. Explicit arguments, such as a forced mode.

Pydantic validates the merged result, with unknown keys forbidden. Further rules:

- **Secrets.** `GROQ_API_KEY`, `FDC_API_KEY` and `INSTACART_API_KEY` are read only from the
  environment, as `SecretStr`. A secret key found in any YAML layer is a startup error.
- **Fail fast.** Each profile lists `required_secrets`. A missing value, or a placeholder such as
  `changeme`, stops startup with an error that names the variable but never its value. The
  original Pydantic error is not chained, because it embeds input values.
- **Offline stays offline.** `offline` mode must use the `read_only` cache policy, so it can never
  fall through to the network.
- **Mode safety.** The mode is checked against its allowed values before any profile path is
  built from it.
- **Root.** The project root is `$NUTRICART_ROOT`, or the working directory. Relative paths
  resolve against it.
- **Documentation.** `.env.example` documents every variable with its default and its
  recommended production value. A test enumerates the settings model and fails if a variable is
  missing, undocumented, or documented with a default that disagrees with `base.yaml`.

### Consequences

- Good: an operator changes any limit, timeout, retry count or flag in the environment.
- Good: documentation of configuration cannot silently drift from the code.
- Bad: each default appears in `base.yaml` and is repeated as a comment in `.env.example`. The
  drift test makes that repetition safe.
