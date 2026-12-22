"""GET /api/templates: every template the parser learned, by ID, with its lines in a span."""

from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient

from api_testing import Rows, at, iso, line, problem
from platform_api.reading import encode

DAY = timedelta(days=1)


def _counts(body: dict[str, object]) -> list[tuple[int, str, int]]:
    items = body["items"]
    assert isinstance(items, list)
    return [(item["template_id"], item["template"], item["lines"]) for item in items]


def test_templates_count_their_lines_in_the_day_up_to_the_newest_line(
    viewer: TestClient, rows: Rows
) -> None:
    rows.logs(
        line(at(0.5)),  # the newest: the span ends with its minute, at 10:01
        line(at(-5)),
        line(at(1) - DAY),  # the span's first moment
        line(at(1) - DAY - timedelta(microseconds=1)),  # just before it
        line(at(-3), "shop-payments", "payment declined", template_id=2),
        templates={1: "order placed", 2: "payment <*>", 3: "never written"},
    )

    body = viewer.get("/api/templates").json()

    assert (body["since"], body["until"]) == (iso(at(1) - DAY), iso(at(1)))
    assert _counts(body) == [(1, "order placed", 3), (2, "payment <*>", 1), (3, "never written", 0)]
    assert body["next"] is None
    first = body["items"][0]
    assert set(first) == {"template_id", "template", "first_seen", "updated_at", "lines"}


def test_templates_in_a_span_asked_for(viewer: TestClient, rows: Rows) -> None:
    rows.logs(line(at(0)), line(at(10)), line(at(20)), templates={1: "order placed"})
    body = viewer.get("/api/templates", params={"since": iso(at(5)), "until": iso(at(20))}).json()
    assert _counts(body) == [(1, "order placed", 1)]  # until is not included


def test_templates_come_a_page_at_a_time_in_the_order_they_were_learned(
    viewer: TestClient, rows: Rows
) -> None:
    rows.logs(line(at(0)), templates={n: f"template {n}" for n in range(1, 6)})
    shown: list[int] = []
    cursor = None
    pages = 0
    while True:
        params = {"limit": "2"} if cursor is None else {"limit": "2", "cursor": cursor}
        body = viewer.get("/api/templates", params=params).json()
        shown += [template_id for template_id, _, _ in _counts(body)]
        pages += 1
        cursor = body["next"]
        if cursor is None:
            break
    assert (shown, pages) == ([1, 2, 3, 4, 5], 3)


def test_with_no_lines_stored_the_span_ends_now(viewer: TestClient, rows: Rows) -> None:
    rows.logs(templates={1: "order placed"})
    before = datetime.now(UTC)
    body = viewer.get("/api/templates").json()
    until = datetime.fromisoformat(body["until"])
    assert before <= until <= datetime.now(UTC)
    assert _counts(body) == [(1, "order placed", 0)]


def test_a_cursor_from_another_list_is_refused(viewer: TestClient, rows: Rows) -> None:
    answer = viewer.get("/api/templates", params={"cursor": encode((at(0), "a1"))})
    assert (answer.status_code, answer.json()) == (422, problem(422, "cursor not valid"))
