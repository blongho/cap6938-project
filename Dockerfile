# syntax=docker/dockerfile:1
# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
#
# Multi-stage image for amd64 and arm64. The runtime stage is distroless: no shell and no
# package manager, it runs as a non-root user, and it works on a read-only root filesystem.
# Base images are pinned by digest. Dependabot proposes updates.

ARG UV_IMAGE=ghcr.io/astral-sh/uv:0.11.2-debian-slim@sha256:1efa77c494ca09248522aa8160a2907f5c481eda4287ffdaf32578a0fa1d2c96
ARG RUNTIME_IMAGE=gcr.io/distroless/cc-debian13:nonroot@sha256:e792ab3d241a468a4fd7519ddbbebe66b49b5f365771716ea688ad40b6c6f1c2

FROM ${UV_IMAGE} AS build
# A uv-managed CPython lives under /opt/python. Its absolute paths are the same in both stages,
# so the virtual environment copied below still points at a valid interpreter.
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_INSTALL_DIR=/opt/python \
    UV_PYTHON_PREFERENCE=only-managed \
    UV_PROJECT_ENVIRONMENT=/opt/venv
WORKDIR /src
COPY .python-version pyproject.toml uv.lock README.md ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv python install && uv sync --frozen --no-default-groups --no-install-project
COPY src ./src
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-default-groups --no-editable

# The demo adds the ui dependency group; the API image never carries it.
FROM build AS build-demo
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-default-groups --group ui --no-editable

FROM ${RUNTIME_IMAGE} AS runtime-base
LABEL org.opencontainers.image.title="NutriCart" \
      org.opencontainers.image.description="Research prototype: knowledge-grounded meal planning for dietitians. Not a medical device." \
      org.opencontainers.image.licenses="MIT"
ENV PATH=/opt/venv/bin:/usr/bin:/bin \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    NUTRICART_ROOT=/app
COPY --from=build /opt/python /opt/python
WORKDIR /app
COPY config ./config
COPY data/kg ./data/kg
# Recorded replies and invented store products: offline mode replays them, and live mode falls
# back to the recorded LLM and FoodData Central replies (never to the store's).
COPY data/fixtures ./data/fixtures
# What planning reads: the recipes, their committed vectors and cross-encoder scores, and the
# nutrient table. The benchmark notes are the demo's example notes, and the demo's scenarios
# name the scripted conversation whose requests the chat offers.
COPY data/recipes/recipes.jsonl ./data/recipes/recipes.jsonl
COPY data/index ./data/index
COPY data/nutrition/ingredients.jsonl data/nutrition/reference_intakes.yaml ./data/nutrition/
COPY data/benchmark/notes.jsonl data/benchmark/conversations.jsonl ./data/benchmark/
COPY data/demo/scenarios.yaml ./data/demo/scenarios.yaml
USER nonroot

# `docker build --target demo`: the Streamlit demo on port 8501.
FROM runtime-base AS demo
COPY --from=build-demo /opt/venv /opt/venv
# Streamlit writes small state files under HOME; the root filesystem is read-only.
ENV HOME=/tmp
EXPOSE 8501
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["/opt/venv/bin/python", "-m", "nutricart.interfaces.ui.healthcheck"]
ENTRYPOINT ["/opt/venv/bin/nutricart-demo"]

# The default target, last so a plain `docker build` gives the API.
FROM runtime-base AS api
COPY --from=build /opt/venv /opt/venv
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD ["/opt/venv/bin/python", "-m", "nutricart.interfaces.api.healthcheck"]
ENTRYPOINT ["/opt/venv/bin/nutricart-api"]
