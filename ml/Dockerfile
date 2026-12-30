# The image that trains the shop's models again (ADR 0107): Python 3.12 with logad and what
# `logad retrain` and `logad promote` need, installed by uv from the lockfile. Neither PyTorch
# nor the HDFS benchmark's packages. In a cluster two timed jobs run it; in Compose it is
# started by hand.
# Built from the repo root: docker build -f ml/Dockerfile .

FROM ghcr.io/astral-sh/uv:0.13.14 AS uv

FROM python:3.12-slim-bookworm AS build
COPY --from=uv /uv /usr/local/bin/uv
# Compile to bytecode now (faster start); copy files, not links, out of uv's cache;
# use the image's Python, never download one.
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv
WORKDIR /src
COPY pyproject.toml uv.lock ./
COPY libs/log-templates libs/log-templates
COPY ml/pyproject.toml ml/README.md ml/
COPY ml/src ml/src
# Exactly the locked versions (--frozen), without dev tools (--no-dev), and the
# workspace packages built in, not linked to /src (--no-editable).
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-editable --package logad --extra retraining

FROM python:3.12-slim-bookworm
# What Debian has fixed since this base image was built (ADR 0084). The same line in every
# service's image, right after FROM: they share the layer.
RUN apt-get update && apt-get upgrade -y && rm -rf /var/lib/apt/lists/*
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin retraining
COPY --from=build /app/.venv /app/.venv
COPY ml/params.yaml /app/params.yaml
# It can write to /tmp only. No usage telemetry from MLflow, which also looks for a git that is
# not here.
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    HOME=/tmp \
    MLFLOW_DISABLE_TELEMETRY=true \
    MLFLOW_DISABLE_AGENT_HINT=1 \
    GIT_PYTHON_REFRESH=quiet
# The commit that the models it registers are tagged with. Last: it is another one each time.
ARG GIT_COMMIT=
ENV GIT_COMMIT=$GIT_COMMIT
WORKDIR /app
# retraining, by its number: Kubernetes cannot tell from a name that it is not root.
USER 10001
# How the trials stand. It decides nothing.
CMD ["logad", "promote", "--params", "params.yaml", "--dry-run"]
