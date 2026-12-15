"""The orders API against a real Postgres (through Toxiproxy) and a fake shop-payments."""

import asyncio
import re
import uuid
from typing import Any

import httpx
import pytest

from orders_testing import Answer, Database, an_order, log_line, payments_ok, running_shop

UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")


def test_saves_the_order_and_pays_for_it(database: Database) -> None:
    with running_shop(database) as shop:
        response = shop.http.post("/orders", json=an_order(), headers={"x-request-id": "req-7"})

        assert response.status_code == 201
        order = response.json()
        assert UUID.match(order["order_id"])
        assert order | {"order_id": "", "created_at": ""} == {
            "order_id": "",
            "cart_id": "cart-1",
            "status": "paid",
            "items": an_order()["items"],
            "total_cents": 6993,
            "currency": "EUR",
            "payment_id": "pay-1",
            "created_at": "",
        }
        assert shop.payments.received == [
            (
                "/payments/authorize",
                {"order_id": order["order_id"], "amount_cents": 6993, "currency": "EUR"},
            ),
            ("/payments/pay-1/capture", {}),
        ]
        assert shop.http.get(f"/orders/{order['order_id']}").json() == order

        paid = log_line(shop.lines, msg="order paid")
        assert paid["order_id"] == order["order_id"]
        assert paid["request_id"] == "req-7"
        assert paid["payment_id"] == "pay-1"
        completed = log_line(shop.lines, msg="request completed", route="/orders")
        assert re.match(r"^[0-9a-f]{32}$", completed["trace_id"])  # ADR 0017
        assert re.match(r"^[0-9a-f]{16}$", completed["span_id"])
        assert (paid["trace_id"], paid["span_id"]) == (completed["trace_id"], completed["span_id"])
        assert completed | {"time": "", "duration_ms": 0, "trace_id": "", "span_id": ""} == {
            "level": "info",
            "time": "",
            "service": "shop-orders",
            "request_id": "req-7",
            "trace_id": "",
            "span_id": "",
            "method": "POST",
            "route": "/orders",
            "status_code": 201,
            "duration_ms": 0,
            "msg": "request completed",
        }


def test_no_library_lines_with_values_in_the_text(database: Database) -> None:
    # httpx logs each call as "HTTP Request: POST http://…/payments/pay_…/capture …": a new
    # template for every payment ID, which the models would take for an anomaly (ADR 0014).
    with running_shop(database) as shop:
        shop.http.post("/orders", json=an_order()).raise_for_status()

        log_line(shop.lines, msg="request completed", route="/orders")
        assert [line["msg"] for line in shop.lines() if line.get("logger") == "httpx"] == []


def test_unknown_orders_and_routes_answer_404(database: Database) -> None:
    with running_shop(database) as shop:
        missing = shop.http.get(f"/orders/{uuid.uuid4()}")
        assert missing.status_code == 404
        assert missing.json()["error"] == "order_not_found"

        not_an_id = shop.http.get("/orders/42")
        assert not_an_id.status_code == 400
        assert not_an_id.json()["error"] == "invalid_request"

        no_route = shop.http.get("/basket")
        assert no_route.status_code == 404
        assert no_route.json() == {"error": "not_found", "message": "no route for GET /basket"}

        route = log_line(shop.lines, msg="request completed", status_code=404, route=None)
        assert route["level"] == "info"  # the client's mistake


@pytest.mark.parametrize(
    ("case", "body"),
    [
        ("a total that is not the sum", an_order(total_cents=7000)),
        ("a product twice", an_order(items=[an_order()["items"][0]] * 2, total_cents=5996)),
        ("no items", an_order(items=[], total_cents=0)),
        ("a quantity as text", an_order(items=[{**an_order()["items"][0], "quantity": "2"}])),
        ("zero of a product", an_order(items=[{**an_order()["items"][0], "quantity": 0}])),
        ("a currency in lowercase", an_order(currency="eur")),
        ("no cart ID", {k: v for k, v in an_order().items() if k != "cart_id"}),
    ],
)
def test_refuses_an_order_that_is_not_valid(
    database: Database, case: str, body: dict[str, Any]
) -> None:
    with running_shop(database) as shop:
        response = shop.http.post("/orders", json=body)

        assert response.status_code == 400, case
        assert response.json()["error"] == "invalid_request"
        assert shop.payments.received == []
        assert database.scalar("SELECT count(*) FROM orders") == 0


def test_explains_a_total_that_does_not_add_up(database: Database) -> None:
    with running_shop(database) as shop:
        response = shop.http.post("/orders", json=an_order(total_cents=7000))
        assert "total_cents is 7000, but the items add up to 6993" in response.json()["message"]


def test_refuses_a_body_that_is_not_json(database: Database) -> None:
    with running_shop(database) as shop:
        response = shop.http.post(
            "/orders", content=b"{not json", headers={"content-type": "application/json"}
        )
        assert response.status_code == 400
        assert response.json()["error"] == "invalid_request"


def declined(request: httpx.Request) -> httpx.Response:
    return httpx.Response(402, json={"error": "card_declined", "message": "declined"})


def test_a_declined_payment_answers_402_and_keeps_the_order(database: Database) -> None:
    with running_shop(database, answer=declined) as shop:
        response = shop.http.post("/orders", json=an_order())

        assert response.status_code == 402
        assert response.json() == {
            "error": "payment_declined",
            "message": "the payment was declined",
        }
        assert shop.payments.paths == ["/payments/authorize"]  # no capture
        assert database.scalar("SELECT status FROM orders") == "payment_declined"
        line = log_line(shop.lines, msg="payment declined")
        assert line["level"] == "warn"
        assert line["code"] == "card_declined"


def answer(status: int, body: Any = None, content: bytes | None = None) -> Answer:
    def reply(_: httpx.Request) -> httpx.Response:
        if content is not None:
            return httpx.Response(status, content=content)
        return httpx.Response(status, json=body)

    return reply


async def too_slow(_: httpx.Request) -> httpx.Response:
    await asyncio.sleep(2)
    return httpx.Response(201, json={"payment_id": "pay-1", "status": "authorized"})


def unreachable(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("connection refused", request=request)


def capture_fails(request: httpx.Request) -> httpx.Response:
    if request.url.path.endswith("/capture"):
        return httpx.Response(500, json={"error": "internal"})
    return payments_ok(request)


@pytest.mark.parametrize(
    ("what", "reply", "status", "reason"),
    [
        ("answers 503", answer(503, {"error": "unavailable"}), 502, "error_status"),
        ("answers without a payment ID", answer(201, {"status": "ok"}), 502, "bad_response"),
        (
            "answers with a body that is not JSON",
            answer(201, content=b"<html>"),
            502,
            "bad_response",
        ),
        ("does not answer in time", too_slow, 504, "timeout"),
        ("cannot be reached", unreachable, 502, "unreachable"),
        ("fails to capture", capture_fails, 502, "error_status"),
    ],
)
def test_when_payments_fails_the_order_is_marked_failed(
    database: Database, what: str, reply: Answer, status: int, reason: str
) -> None:
    with running_shop(database, answer=reply, payments_timeout_ms=200) as shop:
        response = shop.http.post("/orders", json=an_order())

        assert response.status_code == status, what
        assert response.json() == {
            "error": f"payments_{reason}",
            "message": "the payment could not be made; try again",
        }
        assert database.scalar("SELECT status FROM orders") == "payment_failed"
        failed = log_line(shop.lines, msg="payment failed")
        assert failed["level"] == "error"
        assert failed["reason"] == reason
        completed = log_line(shop.lines, msg="request completed", status_code=status)
        assert completed["level"] == "error"  # a 5xx is the shop's failure


def test_a_bug_answers_500_without_details(database: Database) -> None:
    def broken(_: httpx.Request) -> httpx.Response:
        raise RuntimeError("cannot read 'total' of None")

    with running_shop(database, answer=broken) as shop:
        response = shop.http.post("/orders", json=an_order())

        assert response.status_code == 500
        assert response.json() == {"error": "internal", "message": "something went wrong"}
        error = log_line(shop.lines, msg="unexpected error")
        assert error["err"]["type"] == "RuntimeError"
        assert log_line(shop.lines, msg="request completed", status_code=500)["level"] == "error"


def test_health_and_readiness(database: Database) -> None:
    with running_shop(database) as shop:
        assert shop.http.get("/healthz").json() == {"status": "ok"}
        assert shop.http.get("/readyz").json() == {"status": "ready"}
        started = log_line(shop.lines, msg="orders started")
        assert started["address"].startswith("http://127.0.0.1:")
