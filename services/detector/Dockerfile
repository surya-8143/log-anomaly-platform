# The detector's image (ADR 0037): Python 3.12 with the service and its runtime packages
# only, installed by uv from the lockfile: ONNX Runtime and numpy for the models, never
# PyTorch or scikit-learn, nor the mlflow package (httpx asks MLflow's REST API). The
# models are not in it: it fetches them from MLflow into /var/lib/detector/models.
# Built from the repo root: docker build -f services/detector/Dockerfile .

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
COPY ml/pyproject.toml ml/README.md ml/
COPY libs/py-common libs/py-common
COPY services/detector services/detector
# Exactly the locked versions (--frozen), without dev tools (--no-dev), and the
# workspace packages built in, not linked to /src (--no-editable).
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-editable --package detector

FROM python:3.12-slim-bookworm
# What Debian has fixed since this base image was built (ADR 0084). The same line in every
# service's image, right after FROM: they share the layer.
RUN apt-get update && apt-get upgrade -y && rm -rf /var/lib/apt/lists/*
# An ordinary user, not root. The models' cache is its own: a volume mounted there
# starts as a copy of this folder, owner included.
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin detector \
    && mkdir -p /var/lib/detector/models \
    && chown -R detector /var/lib/detector
COPY --from=build /app/.venv /app/.venv
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1
# detector, by its number: Kubernetes cannot tell from a name that it is not root.
USER 10001
EXPOSE 8130
# `detector migrate` runs first, as its own container (docker-compose.yml).
CMD ["detector", "run"]
