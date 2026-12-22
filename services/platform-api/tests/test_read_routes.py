"""Who may read the dashboard's data: anyone signed in, the demo viewer as much as the
admin, and nobody else. (Task 6.6 adds the whole permission matrix.)"""

import pytest
from fastapi.testclient import TestClient

from api_testing import ADMIN, ADMIN_PASSWORD, Rows

READS = [
    "/api/health",
    "/api/scores",
    "/api/logs",
    "/api/templates",
    "/api/anomalies",
    "/api/incidents",
    "/api/models",
    "/api/model-events",
]


@pytest.mark.parametrize("path", [*READS, "/api/incidents/i1"])
@pytest.mark.parametrize("authorization", [None, "Bearer not-a-token"])
def test_every_read_needs_a_sign_in(
    client: TestClient, path: str, authorization: str | None
) -> None:
    headers = {} if authorization is None else {"Authorization": authorization}
    answer = client.get(path, headers=headers)
    assert answer.status_code == 401
    assert answer.headers["www-authenticate"] == "Bearer"


@pytest.mark.parametrize("path", READS)
def test_the_demo_viewer_reads_everything(viewer: TestClient, rows: Rows, path: str) -> None:
    assert viewer.get(path).status_code == 200


@pytest.mark.parametrize("path", READS)
def test_the_admin_reads_everything(client: TestClient, rows: Rows, path: str) -> None:
    signed_in = client.post("/api/auth/login", json={"username": ADMIN, "password": ADMIN_PASSWORD})
    token = signed_in.json()["access_token"]
    assert client.get(path, headers={"Authorization": f"Bearer {token}"}).status_code == 200
