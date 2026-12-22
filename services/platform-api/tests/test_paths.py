"""Paths (ADR 0062): every route but the probes is under /api, the docs pages too, so the
dashboard, served from the same website, can give its own pages any other path."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from platform_api.config import PREFIX

AT_THE_ROOT = {"/healthz", "/readyz", "/probe/admin"}  # the probes, and conftest's route


def test_every_route_but_the_probes_is_under_the_prefix(app: FastAPI) -> None:
    paths = set(app.openapi()["paths"])

    assert paths >= AT_THE_ROOT
    assert sorted(path for path in paths - AT_THE_ROOT if not path.startswith(f"{PREFIX}/")) == []


@pytest.mark.parametrize("page", ["docs", "redoc", "openapi.json"])
def test_the_docs_are_under_the_prefix_and_nowhere_else(page: str, client: TestClient) -> None:
    assert client.get(f"{PREFIX}/{page}").status_code == 200
    assert client.get(f"/{page}").status_code == 404


def test_the_probes_stay_at_the_root(client: TestClient) -> None:
    assert client.get("/healthz").status_code == 200
    assert client.get(f"{PREFIX}/healthz").status_code == 404
