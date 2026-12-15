"""The orders HTTP API (ADR 0015). JSON in and out; errors answer {"error", "message"}.

GET  /healthz              liveness: the process answers
GET  /readyz               readiness: the database answers too
POST /orders               save the order, then authorize and capture its payment
GET  /orders/{order_id}
GET  /metrics              Prometheus metrics (ADR 0017)
     /admin/...            fault hooks, with FAULT_TOKEN (ADR 0018)
"""

import asyncio
import contextlib
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from opentelemetry.sdk.trace import TracerProvider
from sqlalchemy import text, update
from starlette.exceptions import HTTPException

from py_common.logs import get_logger
from shop_orders.config import Settings
from shop_orders.db import Database, DatabaseError, create_engine, create_sessions
from shop_orders.faults import ADMIN_PREFIX, AdminHooks, Faults, fault_dependency, leak_loop
from shop_orders.middleware import RequestLogMiddleware
from shop_orders.models import Order, OrderItem, OrderStatus
from shop_orders.payments import (
    HttpPaymentsClient,
    PaymentDeclinedError,
    PaymentsClient,
    PaymentsError,
)
from shop_orders.schemas import OrderOut, OrderRequest
from shop_orders.telemetry import (
    METRICS_CONTENT_TYPE,
    METRICS_PATH,
    Metrics,
    new_tracer_provider,
    trace_requests,
)

logger = get_logger()


class ApiError(Exception):
    """An answer with an error code: {"error": code, "message": message}."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


class _Resources:
    """What the routes use; made when the app starts, closed when it stops."""

    database: Database
    payments: PaymentsClient


def create_app(
    settings: Settings,
    *,
    payments_transport: httpx.AsyncBaseTransport | None = None,
    tracer_provider: TracerProvider | None = None,
    faults: Faults | None = None,
) -> FastAPI:
    """The API. Tests replace the network to shop-payments with `payments_transport`,
    and may pass a `tracer_provider` that records spans and `faults` with a fake clock."""
    res = _Resources()
    tracing = tracer_provider or new_tracer_provider()
    metrics = Metrics()
    faults = faults or Faults()
    # The shop's routes get the faults; the probes and /metrics do not.
    with_faults = [Depends(fault_dependency(faults))]

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        engine = create_engine(settings)
        res.database = Database(create_sessions(engine), settings.db_timeout_ms)
        res.payments = HttpPaymentsClient(
            settings.payments_url,
            settings.payments_timeout_ms,
            transport=payments_transport,
            tracer_provider=tracing,
        )
        logger.info("orders started", address=f"http://{settings.host}:{settings.port}")
        leaking = asyncio.create_task(leak_loop(faults)) if settings.fault_hooks else None
        try:
            yield
        finally:
            logger.info("orders stopping")
            if leaking:
                leaking.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await leaking
            await res.payments.aclose()
            await engine.dispose()
            if tracer_provider is None:  # ours to stop; with an exporter, this sends the rest
                tracing.shutdown()

    app = FastAPI(title="shop-orders", lifespan=lifespan, docs_url=None, redoc_url=None)
    app.add_middleware(RequestLogMiddleware, metrics=metrics)
    untraced = ""
    if settings.fault_hooks:
        # Outside the request log middleware, and not traced: admin requests are silent.
        token = settings.fault_token.get_secret_value()
        app.add_middleware(AdminHooks, faults=faults, token=token)
        untraced = ADMIN_PREFIX
    # Outermost: the request log line is written inside the span.
    trace_requests(app, tracing, untraced=untraced)

    @app.exception_handler(ApiError)
    async def api_error(_: Request, exc: ApiError) -> JSONResponse:
        return _answer(exc.status, exc.code, exc.message)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(_: Request, exc: RequestValidationError) -> JSONResponse:
        first = exc.errors()[0]
        where = ".".join(str(part) for part in first["loc"])
        return _answer(400, "invalid_request", f"{where}: {first['msg']}")

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException) -> JSONResponse:
        if exc.status_code == 404:
            return _answer(404, "not_found", f"no route for {request.method} {request.url.path}")
        code = "method_not_allowed" if exc.status_code == 405 else "http_error"
        return _answer(exc.status_code, code, str(exc.detail))

    @app.exception_handler(DatabaseError)
    async def database_error(_: Request, exc: DatabaseError) -> JSONResponse:
        logger.error("database error", reason=exc.reason, detail=str(exc))
        status = 504 if exc.reason == "timeout" else 503
        return _answer(status, f"database_{exc.reason}", "the database is not answering; try again")

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get(METRICS_PATH, include_in_schema=False)
    async def prometheus_metrics() -> Response:
        return Response(metrics.render(), media_type=METRICS_CONTENT_TYPE)

    @app.get("/readyz")
    async def readyz() -> dict[str, str]:
        async with res.database.step() as session:
            await session.execute(text("SELECT 1"))
        return {"status": "ready"}

    @app.post("/orders", status_code=201, dependencies=with_faults)
    async def create_order(body: OrderRequest) -> OrderOut:
        order = Order(
            id=uuid.uuid4(),
            cart_id=body.cart_id,
            status="pending",
            total_cents=body.total_cents,
            currency=body.currency,
            items=[
                OrderItem(
                    line=number,
                    product_id=line.product_id,
                    quantity=line.quantity,
                    unit_price_cents=line.unit_price_cents,
                )
                for number, line in enumerate(body.items, start=1)
            ],
        )
        async with res.database.step() as session:
            session.add(order)
        log = logger.bind(order_id=str(order.id), cart_id=order.cart_id)
        log.info("order created", items=len(order.items), total_cents=order.total_cents)

        started = time.perf_counter()
        try:
            authorized = await res.payments.authorize(order.id, order.total_cents, order.currency)
            captured = await res.payments.capture(authorized.payment_id)
        except PaymentDeclinedError as declined:
            await set_status(order, "payment_declined")
            log.warning("payment declined", code=declined.code, duration_ms=_since(started))
            raise ApiError(402, "payment_declined", "the payment was declined") from None
        except PaymentsError as error:
            await set_status(order, "payment_failed")
            log.error(
                "payment failed",
                reason=error.reason,
                upstream_status=error.status,
                duration_ms=_since(started),
                detail=str(error),
            )
            status = 504 if error.reason == "timeout" else 502
            raise ApiError(
                status, f"payments_{error.reason}", "the payment could not be made; try again"
            ) from None

        await set_status(order, "paid", payment_id=captured.payment_id)
        log.info("order paid", payment_id=captured.payment_id, duration_ms=_since(started))
        return OrderOut.of(order)

    @app.get("/orders/{order_id}", dependencies=with_faults)
    async def get_order(order_id: uuid.UUID) -> OrderOut:
        async with res.database.step() as session:
            order = await session.get(Order, order_id)
        if order is None:
            raise ApiError(404, "order_not_found", "no order with that ID")
        return OrderOut.of(order)

    async def set_status(order: Order, status: OrderStatus, payment_id: str | None = None) -> None:
        async with res.database.step() as session:
            await session.execute(
                update(Order)
                .where(Order.id == order.id)
                .values(status=status, payment_id=payment_id)
            )
        order.status = status
        order.payment_id = payment_id

    return app


def _answer(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse({"error": code, "message": message}, status_code=status)


def _since(started: float) -> float:
    return round((time.perf_counter() - started) * 1000, 2)
