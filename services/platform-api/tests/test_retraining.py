"""GET and POST /api/retrainings (ADR 0108): the retraining's history, and an admin's wish
for one now. That `logad` answers the wish is ml/tests/test_runs.py's."""

from __future__ import annotations

import threading
from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from api_testing import ADMIN, ADMIN_PASSWORD, Clock, Rows, at, iso, problem
from detector.store import retrainings
from ingestor_testing import Database
from platform_api.retraining import LONGEST

PATH = "/api/retrainings"
WINDOWS = {
    "model": "shop_windows",
    "version": 5,
    "champion_version": 4,
    "passed": True,
    "why": "better than the champion",
}
TRACES = {**WINDOWS, "model": "shop_traces", "version": 3, "passed": False, "why": "no better"}


@pytest.fixture
def admin(client: TestClient) -> TestClient:
    answer = client.post("/api/auth/login", json={"username": ADMIN, "password": ADMIN_PASSWORD})
    client.headers["Authorization"] = f"Bearer {answer.json()['access_token']}"
    return client


def run(minutes: float, status: str = "trained", **fields: Any) -> dict[str, Any]:
    """One that began `minutes` after the tests' time and took one."""
    return {
        "asked_by": "schedule",
        "started_at": at(minutes),
        "ended_at": at(minutes + 1),
        "status": status,
        "results": [],
        **fields,
    }


def test_the_history_is_what_logad_wrote_the_newest_first(viewer: TestClient, rows: Rows) -> None:
    rows.add(
        retrainings,
        run(0, detail="trained on 20.9 hours", results=[WINDOWS, TRACES]),
        run(10, "nothing", asked_by="hand", detail="0 faults of chaos"),
        run(20, "failed", asked_by="admin", request_id=1, detail="MLflow is not reachable"),
    )

    answer = viewer.get(PATH)

    assert answer.status_code == 200
    page = answer.json()
    assert (page["next"], page["waiting"]) == (None, None)
    failed, nothing, trained = page["items"]
    assert trained == {
        "run_id": trained["run_id"],
        "asked_by": "schedule",
        "started_at": iso(at(0)),
        "ended_at": iso(at(1)),
        "status": "trained",
        "detail": "trained on 20.9 hours",
        "results": [WINDOWS, TRACES],
    }
    assert (nothing["asked_by"], nothing["status"]) == ("hand", "nothing")
    assert (failed["asked_by"], failed["detail"]) == ("admin", "MLflow is not reachable")


def test_the_history_comes_in_pages(viewer: TestClient, rows: Rows) -> None:
    rows.add(retrainings, *(run(n) for n in range(5)))
    seen, cursor = [], None
    while True:
        page = viewer.get(PATH, params={"limit": 2, **({"cursor": cursor} if cursor else {})})
        seen += [item["started_at"] for item in page.json()["items"]]
        if (cursor := page.json()["next"]) is None:
            break
    assert seen == [iso(at(n)) for n in (4, 3, 2, 1, 0)]


def test_a_run_that_was_cut_off_is_not_at_work_for_ever(
    viewer: TestClient, rows: Rows, clock: Clock
) -> None:
    now = clock()
    at_work = {"ended_at": None}
    rows.add(
        retrainings,
        run(0, "running", **at_work) | {"started_at": now - LONGEST - timedelta(seconds=5)},
        run(0, "running", **at_work) | {"started_at": now - LONGEST + timedelta(minutes=1)},
    )

    running, cut_off = viewer.get(PATH).json()["items"]

    assert (running["status"], running["detail"]) == ("running", None)
    assert (cut_off["status"], cut_off["detail"]) == ("failed", "it was cut off")


def test_an_admin_asks_for_one_and_it_waits_for_a_run(
    admin: TestClient, rows: Rows, platform_db: Database
) -> None:
    answer = admin.post(PATH)

    assert answer.status_code == 202
    request = answer.json()
    assert admin.get(PATH).json()["waiting"] == request
    [stored] = platform_db.rows(
        "SELECT request_id, username FROM api.retraining_requests JOIN api.users USING (user_id)"
    )
    assert stored == {"request_id": request["request_id"], "username": ADMIN}

    again = admin.post(PATH)
    assert (again.status_code, again.json()) == (
        409, problem(409, "a retraining is asked for already")
    )  # fmt: skip

    # Any run answers it, also the weekly one.
    rows.add(retrainings, run(0, "running", request_id=request["request_id"], ended_at=None))
    assert admin.get(PATH).json()["waiting"] is None
    later = admin.post(PATH)
    assert later.status_code == 202
    assert later.json()["request_id"] > request["request_id"]


def test_a_viewer_sees_it_and_cannot_ask(
    viewer: TestClient, rows: Rows, platform_db: Database
) -> None:
    answer = viewer.post(PATH)
    assert (answer.status_code, answer.json()) == (403, problem(403, "admins only"))
    assert platform_db.scalar("SELECT count(*) FROM api.retraining_requests") == 0


def test_two_clicks_at_once_ask_once(admin: TestClient, rows: Rows, platform_db: Database) -> None:
    """The second waits until the first is stored, and then sees it."""
    engine = create_engine(platform_db.url)
    codes: list[int] = []
    try:
        with engine.connect() as first:
            first.execute(text("SELECT pg_advisory_lock(x'524554'::int)"))
            click = threading.Thread(target=lambda: codes.append(admin.post(PATH).status_code))
            click.start()
            click.join(timeout=1)
            assert click.is_alive()  # it waits
            first.execute(
                text(
                    "INSERT INTO api.retraining_requests (user_id, at)"
                    " SELECT user_id, now() FROM api.users WHERE role = 'admin'"
                )
            )
            first.commit()
            first.execute(text("SELECT pg_advisory_unlock(x'524554'::int)"))
            click.join(timeout=20)
    finally:
        engine.dispose()
    assert codes == [409]
