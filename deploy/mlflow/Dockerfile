# MLflow tracking server for the local stack (Compose profile "ml", ADR 0006).
# The official MLflow image ships no Postgres driver, so this small image adds one.
FROM python:3.12-slim

ARG MLFLOW_VERSION=3.18.1
ARG PSYCOPG2_VERSION=2.9.13

# No usage telemetry from the server; no pip cache in the image.
ENV MLFLOW_DISABLE_TELEMETRY=true \
    DO_NOT_TRACK=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONUNBUFFERED=1

RUN pip install "mlflow==${MLFLOW_VERSION}" "psycopg2-binary==${PSYCOPG2_VERSION}" \
    && useradd --create-home --uid 10001 mlflow \
    && mkdir /mlartifacts \
    && chown mlflow /mlartifacts

# What Debian has fixed since the base image was built (ADR 0084).
RUN apt-get update && apt-get upgrade -y && rm -rf /var/lib/apt/lists/*

# mlflow, by its number: Kubernetes cannot tell from a name that it is not root.
USER 10001
WORKDIR /home/mlflow
EXPOSE 5000
