"""The calls from shop-orders to shop-payments (task 3.3), as ADR 0015 defines them:

    POST {PAYMENTS_URL}/payments/authorize          {"order_id", "amount_cents", "currency"}
         201 {"payment_id", "status": "authorized"}
         402 {"error": "<why>", "message"}           the card was declined
    POST {PAYMENTS_URL}/payments/{payment_id}/capture
         200 {"payment_id", "status": "captured"}

Every failure becomes a `PaymentsError` with a reason, like the storefront's calls to
orders. A decline is not a failure of the shop: it is a `PaymentDeclinedError`.
"""

import asyncio
import uuid
from dataclasses import dataclass
from typing import Any, Literal, Protocol
from urllib.parse import quote

import httpx
from opentelemetry.sdk.trace import TracerProvider

from shop_orders.telemetry import trace_calls

# timeout: no answer in time; unreachable: no connection; error_status: a non-2xx answer;
# bad_response: a 2xx answer without a payment ID and status.
PaymentsFailure = Literal["timeout", "unreachable", "error_status", "bad_response"]


class PaymentsError(Exception):
    def __init__(self, reason: PaymentsFailure, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.reason: PaymentsFailure = reason
        self.status = status


class PaymentDeclinedError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(f"payment declined ({code})")
        self.code = code


@dataclass(frozen=True)
class Payment:
    payment_id: str
    status: str


class PaymentsClient(Protocol):
    async def authorize(self, order_id: uuid.UUID, amount_cents: int, currency: str) -> Payment: ...
    async def capture(self, payment_id: str) -> Payment: ...
    async def aclose(self) -> None: ...


class HttpPaymentsClient:
    """shop-payments over HTTP. `transport` replaces the network in tests. With a
    `tracer_provider`, each call gets a client span and sends its traceparent (ADR 0017)."""

    def __init__(
        self,
        base_url: str,
        timeout_ms: int,
        transport: httpx.AsyncBaseTransport | None = None,
        tracer_provider: TracerProvider | None = None,
    ) -> None:
        self._timeout_ms = timeout_ms
        # trust_env=False: a proxy set for the laptop's internet must not catch calls
        # between the shop's own services.
        self._client = httpx.AsyncClient(
            base_url=base_url, timeout=timeout_ms / 1000, transport=transport, trust_env=False
        )
        if tracer_provider is not None:
            trace_calls(self._client, tracer_provider)

    async def authorize(self, order_id: uuid.UUID, amount_cents: int, currency: str) -> Payment:
        body = {"order_id": str(order_id), "amount_cents": amount_cents, "currency": currency}
        return await self._post("/payments/authorize", body, may_decline=True)

    async def capture(self, payment_id: str) -> Payment:
        path = f"/payments/{quote(payment_id, safe='')}/capture"
        return await self._post(path, {}, may_decline=False)

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _post(self, path: str, body: dict[str, Any], *, may_decline: bool) -> Payment:
        try:
            # One deadline for the whole exchange: connecting, the answer and its body.
            async with asyncio.timeout(self._timeout_ms / 1000):
                response = await self._client.post(path, json=body)
        except (TimeoutError, httpx.TimeoutException) as exc:
            message = f"no answer from payments within {self._timeout_ms} ms"
            raise PaymentsError("timeout", message) from exc
        except httpx.TransportError as exc:
            message = f"cannot reach payments ({type(exc).__name__}: {exc})"
            raise PaymentsError("unreachable", message) from exc

        if response.status_code == 402 and may_decline:
            raise PaymentDeclinedError(_error_code(response))
        if not response.is_success:
            status = response.status_code
            raise PaymentsError("error_status", f"payments answered {status}", status)
        try:
            data = response.json()
        except ValueError as exc:
            message = "payments answered with a body that is not JSON"
            raise PaymentsError("bad_response", message) from exc
        if not (
            isinstance(data, dict)
            and isinstance(data.get("payment_id"), str)
            and isinstance(data.get("status"), str)
        ):
            raise PaymentsError("bad_response", "payments answered without payment_id and status")
        return Payment(payment_id=data["payment_id"], status=data["status"])


def _error_code(response: httpx.Response) -> str:
    """The `error` of a decline's body, or "declined" when it has none."""
    try:
        data = response.json()
    except ValueError:
        return "declined"
    code = data.get("error") if isinstance(data, dict) else None
    return code if isinstance(code, str) else "declined"
