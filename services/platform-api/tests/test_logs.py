"""GET /api/logs: full-text search and filters over the log lines, the newest or the oldest
first, a page at a time, served by log-ingestor's indexes."""

from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy.dialects import postgresql

from api_testing import Rows, at, iso, line
from platform_api.logs import Order, search

TRACE = "4bf92f3577b34da6a3ce929d0e0e4736"
TEMPLATES = {1: "order placed", 2: "payment <*>", 3: "page served"}
POSTGRES = postgresql.dialect()  # type: ignore[no-untyped-call]


@pytest.fixture
def lines(rows: Rows) -> Rows:
    rows.logs(
        line(at(0), message="order placed", trace_id=TRACE),
        line(
            at(1),
            "shop-payments",
            "Payment DECLINED",
            template_id=2,
            severity="warn",
            trace_id=TRACE,
        ),
        line(at(2), "shop-payments", "payment accepted", template_id=2),
        line(at(3), "shop-storefront", "page served", template_id=3, severity="debug"),
        line(at(4), "shop-orders", "order failed: database error", template_id=1, severity="error"),
        line(at(5), "shop-orders", "declines counted", template_id=1, severity="fatal"),
        templates=TEMPLATES,
    )
    return rows


def _messages(viewer: TestClient, **params: Any) -> list[str]:
    answer = viewer.get("/api/logs", params=params)
    assert answer.status_code == 200, answer.text
    return [item["message"] for item in answer.json()["items"]]


def test_lines_come_newest_first_with_every_field(viewer: TestClient, lines: Rows) -> None:
    body = viewer.get("/api/logs").json()
    assert [item["time"] for item in body["items"]] == [iso(at(n)) for n in range(5, -1, -1)]
    assert body["next"] is None
    payment = body["items"][4]
    assert {key: value for key, value in payment.items() if key != "event_id"} == {
        "time": iso(at(1)),
        "service": "shop-payments",
        "severity": "warn",
        "template_id": 2,
        "message": "Payment DECLINED",
        "attributes": {},
        "trace_id": TRACE,
        "span_id": TRACE[:16],
    }


def test_a_trace_reads_from_its_first_line(viewer: TestClient, lines: Rows) -> None:
    found = _messages(viewer, trace_id=TRACE, order="oldest")
    assert found == ["order placed", "Payment DECLINED"]


@pytest.mark.parametrize(
    ("q", "found"),
    [
        ("declined", ["Payment DECLINED"]),  # any case
        ("decline", []),  # whole words, no stems
        ("payment", ["payment accepted", "Payment DECLINED"]),
        ("payment -declined", ["payment accepted"]),
        ("accepted or failed", ["order failed: database error", "payment accepted"]),
        ('"database error"', ["order failed: database error"]),
        ('"error database"', []),  # a phrase, in its order
        ("order error", ["order failed: database error"]),  # every word
        ("((", []),  # odd input finds nothing, and fails nothing
    ],
)
def test_full_text_search(viewer: TestClient, lines: Rows, q: str, found: list[str]) -> None:
    assert _messages(viewer, q=q) == found


@pytest.mark.parametrize(
    ("params", "found"),
    [
        ({"service": "shop-payments"}, ["payment accepted", "Payment DECLINED"]),
        ({"severity": "error"}, ["order failed: database error"]),
        (
            {"severity": ["error", "fatal"]},
            ["declines counted", "order failed: database error"],
        ),
        ({"template_id": 3}, ["page served"]),
        ({"since": iso(at(2)), "until": iso(at(4))}, ["page served", "payment accepted"]),
        ({"q": "payment", "service": "shop-payments", "severity": "warn"}, ["Payment DECLINED"]),
    ],
)
def test_filters(viewer: TestClient, lines: Rows, params: dict[str, Any], found: list[str]) -> None:
    assert _messages(viewer, **params) == found


@pytest.mark.parametrize("order", ["newest", "oldest"])
def test_pages_cover_every_line_once_across_days_and_ties(
    viewer: TestClient, rows: Rows, order: str
) -> None:
    times = [at(n) for n in range(-3, 3)] + [at(0)] * 3 + [at(0) - timedelta(days=1)]
    rows.logs(
        *[line(time, message=f"line {n}") for n, time in enumerate(times)], templates=TEMPLATES
    )
    seen: list[tuple[str, str]] = []
    cursor = None
    while True:
        params: dict[str, Any] = {"limit": 3, "order": order}
        if cursor is not None:
            params["cursor"] = cursor
        body = viewer.get("/api/logs", params=params).json()
        seen += [(item["time"], item["event_id"]) for item in body["items"]]
        cursor = body["next"]
        if cursor is None:
            break
    assert len(seen) == len(set(seen)) == len(times)
    assert seen == sorted(seen, reverse=order == "newest")


@pytest.mark.parametrize(
    "params",
    [
        {"q": ""},
        {"q": "x" * 201},
        {"severity": "critical"},
        {"order": "random"},
        {"template_id": -1},
        {"trace_id": "t" * 33},
        {"cursor": "not a cursor"},
        {"since": iso(at(1)), "until": iso(at(0))},
    ],
)
def test_a_bad_search_is_refused(viewer: TestClient, rows: Rows, params: dict[str, Any]) -> None:
    assert viewer.get("/api/logs", params=params).status_code == 422


def test_a_search_uses_log_ingestors_full_text_index(engine: Engine, lines: Rows) -> None:
    query = search(q="declined").compile(dialect=POSTGRES)
    with engine.connect() as connection:
        connection.exec_driver_sql("SET enable_seqscan = off")  # 6 lines: a scan is cheaper
        connection.exec_driver_sql("SET enable_indexscan = off")  # nor walking the time index
        plan = connection.exec_driver_sql(f"EXPLAIN {query}", query.params).scalars().all()
    assert any(
        "ix_log_events_message_search" in step or "to_tsvector_idx" in step for step in plan
    ), plan


@pytest.mark.parametrize(
    ("order", "skipped"), [("newest", "log_events_20261222"), ("oldest", "log_events_20261220")]
)
def test_a_page_after_a_cursor_reads_no_day_it_cannot_reach(
    engine: Engine, rows: Rows, order: Order, skipped: str
) -> None:
    day = timedelta(days=1)
    rows.logs(line(at(0) - day), line(at(0)), line(at(0) + day), templates=TEMPLATES)
    query = search(order=order, after=(at(0), "8" * 32)).compile(dialect=POSTGRES)
    with engine.connect() as connection:
        plan = "\n".join(connection.exec_driver_sql(f"EXPLAIN {query}", query.params).scalars())
    assert "log_events_20261221" in plan
    assert skipped not in plan
