"""The clients for Toxiproxy (a real one, Compose's image) and for the shop's fault hooks."""

import asyncio
from collections.abc import Awaitable, Callable, Iterator
from typing import Any

import httpx
import pytest

from chaos_controller.targets import Hooks, TargetError, Toxiproxy
from chaos_testing import TOKEN


def run[T](make: Callable[[], Awaitable[T]]) -> T:
    async def call() -> T:
        return await make()

    return asyncio.run(call())


@pytest.fixture
def api(toxiproxy: str) -> Iterator[str]:
    """Toxiproxy's API, with the orders-db proxy healthy again after each test."""
    yield toxiproxy
    httpx.post(f"{toxiproxy}/reset").raise_for_status()


def on_proxy[T](
    api: str, action: Callable[[Toxiproxy], Awaitable[T]], proxy: str = "orders-db"
) -> T:
    """Runs `action` with a new client (an async client belongs to one event loop)."""

    async def go() -> T:
        client = Toxiproxy(api, proxy)
        try:
            return await action(client)
        finally:
            await client.close()

    return asyncio.run(go())


def state(api: str) -> dict[str, Any]:
    return on_proxy(api, Toxiproxy.state)


def test_an_outage_closes_the_proxy_and_healing_opens_it(api: str) -> None:
    on_proxy(api, Toxiproxy.disable)
    assert state(api)["enabled"] is False

    on_proxy(api, Toxiproxy.heal)
    assert state(api)["enabled"] is True


def test_latency_is_one_toxic_however_often_it_is_added(api: str) -> None:
    async def twice(proxy: Toxiproxy) -> None:
        await proxy.add_latency(300, 50)
        await proxy.add_latency(300, 50)

    on_proxy(api, twice)

    [toxic] = state(api)["toxics"]
    assert toxic["name"] == "chaos_latency"
    assert toxic["stream"] == "downstream"
    assert toxic["attributes"] == {"latency": 300, "jitter": 50}


def test_healing_removes_the_latency_and_is_safe_to_repeat(api: str) -> None:
    async def heal_twice(proxy: Toxiproxy) -> None:
        await proxy.add_latency(300, 0)
        await proxy.heal()
        await proxy.heal()

    on_proxy(api, heal_twice)

    assert state(api)["toxics"] == []
    assert state(api)["enabled"] is True


def test_an_unknown_proxy_is_an_error(api: str) -> None:
    with pytest.raises(TargetError, match=r"toxiproxy: POST /proxies/payments-db: 404"):
        on_proxy(api, Toxiproxy.disable, proxy="payments-db")


def hooks(answer: Callable[[httpx.Request], httpx.Response]) -> Hooks:
    return Hooks("shop-orders", "http://shop-orders", TOKEN, httpx.MockTransport(answer))


def test_a_refused_hook_request_is_an_error() -> None:
    refused = hooks(lambda _: httpx.Response(401, json={"error": "unauthorized"}))

    with pytest.raises(TargetError, match=r"shop-orders: PUT /admin/faults: 401"):
        run(lambda: refused.set(duration_s=60, error_rate=0.3))


def test_a_service_that_does_not_answer_is_an_error() -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    with pytest.raises(TargetError, match=r"shop-orders: ConnectError"):
        run(hooks(down).clear)
