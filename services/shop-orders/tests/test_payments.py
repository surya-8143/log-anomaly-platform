"""The HTTP client to shop-payments, against a fake server in the same process."""

import asyncio
import socket
import uuid
from collections.abc import Awaitable, Callable, Coroutine
from typing import Any

import httpx
import pytest

from shop_orders.payments import HttpPaymentsClient, Payment, PaymentDeclinedError, PaymentsError

ORDER_ID = uuid.UUID("00000000-0000-4000-8000-000000000001")

Handler = Callable[[httpx.Request], Coroutine[None, None, httpx.Response]]


def call[T](handler: Handler, use: Callable[[HttpPaymentsClient], Awaitable[T]]) -> T:
    """Run `use` with a client whose server is `handler`."""

    async def run() -> T:
        client = HttpPaymentsClient(
            "http://payments.test", timeout_ms=200, transport=httpx.MockTransport(handler)
        )
        try:
            return await use(client)
        finally:
            await client.aclose()

    return asyncio.run(run())


def answer(status: int, body: Any = None, content: bytes | None = None) -> Handler:
    async def handler(_: httpx.Request) -> httpx.Response:
        if content is not None:
            return httpx.Response(status, content=content)
        return httpx.Response(status, json=body)

    return handler


def authorize(client: HttpPaymentsClient) -> Awaitable[Payment]:
    return client.authorize(ORDER_ID, 6993, "EUR")


def test_authorize_sends_the_order_and_amount() -> None:
    seen: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(201, json={"payment_id": "pay-1", "status": "authorized"})

    payment = call(handler, authorize)

    assert payment == Payment(payment_id="pay-1", status="authorized")
    assert seen[0].method == "POST"
    assert seen[0].url.path == "/payments/authorize"
    assert seen[0].read() == (
        b'{"order_id":"00000000-0000-4000-8000-000000000001","amount_cents":6993,"currency":"EUR"}'
    )


def test_capture_names_the_payment_in_the_path() -> None:
    seen: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.raw_path.decode())
        return httpx.Response(200, json={"payment_id": "pay/1", "status": "captured"})

    payment = call(handler, lambda client: client.capture("pay/1"))

    assert payment.status == "captured"
    assert seen == ["/payments/pay%2F1/capture"]  # the ID cannot change the path


def test_a_decline_is_not_a_failure() -> None:
    with pytest.raises(PaymentDeclinedError) as declined:
        call(answer(402, {"error": "card_declined", "message": "no"}), authorize)
    assert declined.value.code == "card_declined"

    with pytest.raises(PaymentDeclinedError) as without_body:
        call(answer(402, content=b""), authorize)
    assert without_body.value.code == "declined"


def test_a_402_from_capture_is_a_failure() -> None:
    with pytest.raises(PaymentsError) as failed:
        call(answer(402, {"error": "card_declined"}), lambda client: client.capture("pay-1"))
    assert failed.value.reason == "error_status"


@pytest.mark.parametrize(
    ("handler", "reason", "status"),
    [
        (answer(503, {"error": "unavailable"}), "error_status", 503),
        (answer(201, content=b"<html>oops</html>"), "bad_response", None),
        (answer(201, {"status": "authorized"}), "bad_response", None),  # no payment_id
        (answer(201, ["pay-1"]), "bad_response", None),
    ],
)
def test_failures_carry_a_reason(handler: Handler, reason: str, status: int | None) -> None:
    with pytest.raises(PaymentsError) as failed:
        call(handler, authorize)
    assert failed.value.reason == reason
    assert failed.value.status == status


def test_no_answer_in_time_is_a_timeout() -> None:
    async def slow(_: httpx.Request) -> httpx.Response:
        await asyncio.sleep(2)
        return httpx.Response(201, json={"payment_id": "pay-1", "status": "authorized"})

    with pytest.raises(PaymentsError, match="within 200 ms") as failed:
        call(slow, authorize)
    assert failed.value.reason == "timeout"


def test_nothing_listening_is_unreachable() -> None:
    with socket.socket() as free:  # a port that was just free: nothing listens there
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]

    async def run() -> Payment:
        client = HttpPaymentsClient(f"http://127.0.0.1:{port}", timeout_ms=3000)
        try:
            return await authorize(client)
        finally:
            await client.aclose()

    with pytest.raises(PaymentsError, match="cannot reach payments") as failed:
        asyncio.run(run())
    assert failed.value.reason == "unreachable"
