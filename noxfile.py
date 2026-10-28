# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Task runner. Run sessions through uv so they use the locked environment.

    uv run nox -s lint types tests     # the gate for every change
    uv run nox -s security             # secret scan, vulnerabilities, licenses, REUSE
    uv run nox -s codegen              # regenerate derived artifacts
    uv run nox -s api                  # serve the API on the configured host and port
    uv run nox -s demo                 # serve the Streamlit demo (offline without keys)
    uv run nox -s record -- --split dev  # record live replies for offline replay (needs keys)
    uv run nox -s record -- nutrients    # record FoodData Central foods for the nutrient table
    uv run nox -s index                  # embed recipes and planning queries (downloads the model)
    uv run nox -s archive                # import the archive library (downloads its source files)

Sessions run in the uv-managed project environment rather than building their own, so the
tools and versions are exactly those pinned in ``uv.lock``.
"""

import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

import nox

nox.options.default_venv_backend = "none"
nox.options.sessions = ["lint", "types", "tests"]
nox.options.error_on_external_run = False

ROOT = Path(__file__).parent
# The working-tree scan skips the gitignored .env, which holds real local keys by design. The
# history scan below uses gitleaks' default rules, so a committed .env still fails the build.
WORKTREE_GITLEAKS_CONFIG = ROOT / ".gitleaks-worktree.toml"
# Runtime licenses that may ship with the package; copyleft and unknown licenses fail the build.
ALLOWED_RUNTIME_LICENSES = ";".join(
    [
        "MIT",
        "BSD",
        "Apache",
        "ISC",
        "PSF",
        "Python Software Foundation",
        "Unlicense",
        "0BSD",
    ]
)
# Named exceptions to the allowlist, each pinned to the one license it may have. A change of
# license, or any other copyleft package, still fails the build. certifi is Mozilla's CA bundle:
# MPL-2.0 is file-level copyleft and the package is used unmodified, so the MIT code is unaffected.
RUNTIME_LICENSE_EXCEPTIONS = {"certifi": "Mozilla Public License 2.0 (MPL 2.0)"}
# Recording pace for Groq's free plan (8,000 tokens a minute; a parse takes about 1,300 and an
# agent step about 2,500), and retries long enough to honour its Retry-After. Each can be
# overridden with the same variable in the environment.
RECORD_PACING = {
    "NUTRICART_RATE_LIMITS__LLM__RATE_PER_S": "0.05",
    "NUTRICART_RATE_LIMITS__LLM__BURST": "1",
    "NUTRICART_RATE_LIMITS__LLM__MAX_WAIT_S": "120",
    "NUTRICART_RETRY__MAX_ATTEMPTS": "5",
    "NUTRICART_RETRY__MAX_DELAY_S": "60",
}


@nox.session
def lint(session: nox.Session) -> None:
    """Formatting and lint rules."""
    session.run("ruff", "format", "--check", ".")
    session.run("ruff", "check", ".")


@nox.session
def types(session: nox.Session) -> None:
    """Strict static typing for source, tests and this file."""
    session.run("mypy")


@nox.session
def tests(session: nox.Session) -> None:
    """Unit, integration and end-to-end tests. Extra arguments go to pytest."""
    session.run("pytest", *session.posargs)


@nox.session
def codegen(session: nox.Session) -> None:
    """Regenerate the vocabulary module, OpenAPI document and error-code table."""
    session.run("python", "-m", "nutricart.codegen", *session.posargs)


@nox.session
def api(session: nox.Session) -> None:
    """Serve the HTTP API (offline mode unless NUTRICART_MODE says otherwise)."""
    session.run("nutricart-api")


@nox.session
def demo(session: nox.Session) -> None:
    """Serve the Streamlit demo on the configured host and port."""
    session.run("nutricart-demo")


@nox.session
def archive(session: nox.Session) -> None:
    """Import the archive evaluation library from open-recipe-archive at the pinned commit.

    Downloads the source files once into data/cache/, checks them against the committed
    manifest, and writes data/recipes/archive/recipes.jsonl and report.json. Pass ``--pin``
    to write the manifest instead of checking it.
    """
    session.run("python", "-m", "nutricart.recipes.archive", *session.posargs)


@nox.session
def record(session: nox.Session) -> None:
    """Record live replies into data/fixtures/ for offline replay. Needs the live keys.

    Cached mode is forced, so an existing fixture is reused instead of re-recorded, and the
    fallback is off, so every reply is a real one.
    """
    env = {
        "NUTRICART_MODE": "cached",
        "NUTRICART_CACHE__POLICY": "read_write",
        "NUTRICART_CACHE__RECORD_FIXTURES": "true",
        "NUTRICART_CACHE__FIXTURE_FALLBACK": "false",
        **{name: os.environ.get(name, default) for name, default in RECORD_PACING.items()},
    }
    session.run("python", "-m", "nutricart.record", *session.posargs, env=env)


@nox.session
def eval(session: nox.Session) -> None:  # noqa: A001 - the session's documented name
    """Run an ablation over a split, or build the report (ADR-046).

    ``uv run nox -s eval -- run --config config/ablations/A1.yaml --split dev``. The mode is
    whatever the environment selects; set ``NUTRICART_MODE=offline`` to replay fixtures.
    """
    session.run("python", "-m", "nutricart.evaluation", *session.posargs)


@nox.session
def index(session: nox.Session) -> None:
    """Embed every recipe and planning query into data/index/. Downloads the pinned model once.

    Then precompute the hybrid linker's similarities from the recorded nutrient searches.
    """
    session.run("python", "-m", "nutricart.retrieval.index", *session.posargs)
    session.run("python", "-m", "nutricart.retrieval.index", "--library", "archive")
    session.run("python", "-m", "nutricart.nutrition.similarity")


@nox.session
def security(session: nox.Session) -> None:
    """Secret scan, known vulnerabilities, runtime license allowlist and REUSE compliance."""
    gitleaks = shutil.which("gitleaks")
    if gitleaks is None:
        session.error(
            "gitleaks is not on PATH. Install it from https://github.com/gitleaks/gitleaks "
            "(for example `brew install gitleaks`) and run this session again."
        )
    session.run(
        gitleaks, "dir", "--no-banner", "--redact", "--config", str(WORKTREE_GITLEAKS_CONFIG), ".",
        external=True,
    )  # fmt: skip
    if (ROOT / ".git").exists() and _has_commits(session):
        session.run(gitleaks, "git", "--no-banner", "--redact", ".", external=True)

    with tempfile.TemporaryDirectory() as scratch:
        requirements = Path(scratch) / "requirements.txt"
        session.run(
            "uv", "export", "--frozen", "--all-groups", "--no-emit-project",
            "--output-file", str(requirements), "--quiet", external=True,
        )  # fmt: skip
        session.run(
            "pip-audit", "--strict", "--disable-pip", "--require-hashes",
            "--progress-spinner", "off", "--requirement", str(requirements),
        )  # fmt: skip

        # What ships: the API image's runtime, and the demo image's runtime plus the ui group.
        for name, groups in (("runtime", ()), ("demo", ("--group", "ui"))):
            environment = Path(scratch) / name
            session.run(
                "uv", "sync", "--frozen", "--no-default-groups", *groups, "--no-install-project",
                "--quiet", env={"UV_PROJECT_ENVIRONMENT": str(environment)}, external=True,
            )  # fmt: skip
            python = environment / (
                "Scripts/python.exe" if sys.platform == "win32" else "bin/python"
            )
            session.run(
                "pip-licenses", "--python", str(python), "--from", "mixed", "--partial-match",
                "--allow-only", ALLOWED_RUNTIME_LICENSES,
                "--ignore-packages", *RUNTIME_LICENSE_EXCEPTIONS,
            )  # fmt: skip
            _check_license_exceptions(session, python)

    session.run("reuse", "lint")


def _check_license_exceptions(session: nox.Session, python: Path) -> None:
    report = session.run(
        "pip-licenses", "--python", str(python), "--from", "mixed", "--format", "json",
        "--packages", *RUNTIME_LICENSE_EXCEPTIONS,
        silent=True,
    )  # fmt: skip
    found = {row["Name"].lower(): row["License"] for row in json.loads(str(report))}
    for name, expected in RUNTIME_LICENSE_EXCEPTIONS.items():
        if name in found and found[name] != expected:
            session.error(
                f"{name} is now licensed {found[name]!r} instead of {expected!r}. "
                "Review its exception before allowing it."
            )


def _has_commits(session: nox.Session) -> bool:
    output = session.run(
        "git",
        "rev-list",
        "--max-count=1",
        "--all",
        silent=True,
        external=True,
        success_codes=[0, 128],
    )
    return bool(isinstance(output, str) and output.strip())
