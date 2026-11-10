# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
#
# One-word entry points for reproducing NutriCart. Every target wraps a nox session, the
# command line or docker compose, so the Makefile adds no behaviour of its own.
# `make help` lists the targets. Variables below can be overridden: `make plan NOTE=dev-007`.

SHELL := /bin/bash
.DEFAULT_GOAL := help
# macOS ships GNU Make 3.81, which ignores .SHELLFLAGS, so multi-command recipes start with
# $(STRICT) to stop at the first failure.
STRICT := set -euo pipefail;

# Evaluation replays committed fixtures by default so results are reproducible offline.
# Default: offline. Set EVAL_MODE= (empty) to let the environment choose live or offline.
EVAL_MODE ?= offline
# Split for evaluation runs. Default: dev. The test split needs live recordings first.
SPLIT ?= dev
# Ablations that have recorded replies on the dev split. Default: A1 A2 A3 A4 A6 A7.
ABLATIONS ?= A1 A2 A3 A4 A6 A7
# Note for `make plan`. Default: dev-001 (scenario 1).
NOTE ?= dev-001
# Notes planned back to back by `make plans`. Default: five dev notes.
NOTES ?= dev-001 dev-002 dev-003 dev-004 dev-005
# Env file copied into the zip as .env, so graders run live. Default: .env (gitignored).
# Rotate every key it holds once grading is complete.
GRADING_ENV ?= .env
# Output of `make package`. Default: ../nutricart.zip.
ZIP ?= ../nutricart.zip
# Paths left out of the zip because nothing needs them to run: the proposal, the agent
# instructions, CI and dev-container setup, and the project-history files, so README.md is
# the one guide a grader sees. The untracked docs/ folder is never copied.
# Default: the list below.
PACKAGE_EXCLUDE ?= proposal CLAUDE.md .github .devcontainer CHANGELOG.md SECURITY.md

EVAL := NUTRICART_MODE=$(EVAL_MODE) uv run nox -s eval --

.PHONY: help install check lint types test security codegen demo api plan plans grid \
        up reload down logs eval ablations faults components ranking links report reproduce \
        package verify-package clean

help: ## List the targets
	@grep -hE '^[a-zA-Z_-]+:.*## ' $(MAKEFILE_LIST) | \
	  awk 'BEGIN {FS = ":.*## "}; {printf "  \033[36m%-16s\033[0m %s\n", $$1, $$2}'

# --- Setup and quality gate ------------------------------------------------------------

# The first import from a new .venv can take about 30 s on macOS while native libraries are
# checked; a warm-up import keeps that one-time cost out of the timed demo test.
WARMUP := uv run python -c "import streamlit, numpy, pandas, nutricart.service"

install: ## Install the locked environment (needs uv) and warm up its first import
	uv sync --frozen
	$(WARMUP)

check: ## Lint, type-check and run all tests
	uv run nox -s lint types tests

lint: ## Ruff
	uv run nox -s lint

types: ## mypy --strict
	uv run nox -s types

test: ## pytest
	uv run nox -s tests

security: ## Secret scan (tree and history), vulnerability audit, licences, REUSE
	uv run nox -s security

codegen: ## Regenerate generated files from their sources
	uv run nox -s codegen

# --- Running the system ----------------------------------------------------------------

demo: ## Streamlit demo on http://localhost:8501 (live with keys, offline without)
	uv run nox -s demo

api: ## API on http://127.0.0.1:8000
	uv run nox -s api

plan: ## Plan one note on the command line: make plan NOTE=dev-001
	uv run nutricart plan --note-id $(NOTE)

plans: ## Plan several notes back to back: make plans NOTES="dev-001 dev-002"
	@$(STRICT) for n in $(NOTES); do \
	  echo "=== $$n ==="; \
	  start=$$(date +%s); \
	  uv run nutricart plan --note-id $$n; \
	  echo "--- $$n done in $$(( $$(date +%s) - start ))s"; \
	done

up: reload ## Alias of reload: demo and API in Docker

reload: ## Rebuild and restart the Docker services after a change (runs ./reload)
	./reload
	@echo "Demo: http://127.0.0.1:8501   API: http://127.0.0.1:8000"

down: ## Stop the Docker services
	docker compose down

logs: ## Follow the Docker logs
	docker compose logs -f

# --- Evaluation (offline by default) ---------------------------------------------------

eval: ## Full system (A1) over the split
	$(EVAL) run --config config/ablations/A1.yaml --split $(SPLIT)

ablations: ## Every ablation in ABLATIONS over the split
	@$(STRICT) for a in $(ABLATIONS); do \
	  echo "=== $$a ==="; \
	  $(EVAL) run --config config/ablations/$$a.yaml --split $(SPLIT); \
	done

faults: ## A1 with injected faults (429s, malformed replies)
	$(EVAL) run --config config/ablations/A1.yaml --split $(SPLIT) --faults config/faults/eval.yaml

components: ## Hidden-allergen checker and shopping-list scores
	$(EVAL) components

ranking: ## nDCG and recall of the ranking on judged notes
	$(EVAL) ranking

links: ## Accuracy of the FoodData Central linkers on gold links
	$(EVAL) links

grid: ## Plan 3,120 diet and allergen profiles offline; judge them independently
	$(EVAL) grid

report: ## Gather the newest run of each configuration into one table
	$(EVAL) report

reproduce: check ablations faults components ranking links grid report ## Quality gate, then every offline result

# --- Submission ------------------------------------------------------------------------

package: ## Zip the committed tree and GRADING_ENV (as .env) into ZIP
	@test -f "$(GRADING_ENV)" || { echo "Missing $(GRADING_ENV): put the grading keys there first (see .env.example)."; exit 1; }
	@test -z "$$(git status --porcelain --untracked-files=no)" || echo "Warning: uncommitted changes are NOT in the zip; commit them first."
	@test -d "$$(dirname "$(ZIP)")" || { echo "Folder for $(ZIP) does not exist."; exit 1; }
	@$(STRICT) tmp=$$(mktemp -d); trap 'rm -rf "$$tmp"' EXIT; \
	  git archive --prefix=nutricart/ HEAD | tar -x -C "$$tmp"; \
	  for p in $(PACKAGE_EXCLUDE); do rm -rf "$$tmp/nutricart/$$p"; done; \
	  find "$$tmp/nutricart" \( -name '*.bak*' -o -name '.DS_Store' \) -exec rm -rf {} +; \
	  cp "$(GRADING_ENV)" "$$tmp/nutricart/.env"; \
	  out="$$(cd "$$(dirname "$(ZIP)")" && pwd)/$$(basename "$(ZIP)")"; rm -f "$$out"; \
	  (cd "$$tmp" && zip -qr "$$out" nutricart -x '*.DS_Store'); \
	  echo "Wrote $$out (commit $$(git rev-parse --short HEAD))"

verify-package: ## Unzip ZIP into a temp folder and run the gate and a plan there, offline
	@$(STRICT) tmp=$$(mktemp -d); trap 'rm -rf "$$tmp"' EXIT; \
	  unzip -q "$(ZIP)" -d "$$tmp"; cd "$$tmp/nutricart"; echo "Testing in $$PWD"; \
	  uv sync --frozen; $(WARMUP); \
	  NUTRICART_MODE=offline uv run nox -s tests; \
	  NUTRICART_MODE=offline uv run nutricart plan --note-id dev-001 > /dev/null; \
	  echo "Package verified in a clean folder."

clean: ## Remove caches (keeps eval/runs and data)
	rm -rf .pytest_cache .mypy_cache .ruff_cache .nox
