"""Traces and metrics (ADR 0017).

Traces: OpenTelemetry's FastAPI instrumentation continues the caller's W3C trace (the
``traceparent`` header) or starts a new one, with a server span for each request. The
httpx instrumentation adds a client span to each call to shop-payments and sends its
``traceparent``. Spans are not exported yet. Their IDs go into the log lines written
inside them (``py_common.logs``), where the detector groups one request's lines across
services.

Metrics: ``GET /metrics``, in the Prometheus text format. One histogram gives rate,
errors and duration (RED) per method, route and status code, with the same name, labels
and buckets in every shop service; process and Python runtime metrics come with it.
"""

import httpx
from fastapi import FastAPI
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    GCCollector,
    Histogram,
    PlatformCollector,
    ProcessCollector,
    disable_created_metrics,
    generate_latest,
)

SERVICE = "shop-orders"

# Prometheus scrapes here. Its requests are not logged, traced or counted: they are the
# monitoring looking at the shop, not the shop's traffic.
METRICS_PATH = "/metrics"
METRICS_CONTENT_TYPE = CONTENT_TYPE_LATEST

# 5 ms to 10 s, the same buckets in every shop service (Go's and prom-client's defaults).
_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10)
# Any other method is counted as _OTHER, so that made-up methods cannot create new time
# series (the name OpenTelemetry uses for the same purpose).
_STANDARD_METHODS = frozenset(
    {"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "CONNECT", "TRACE"}
)

# No "_created" series next to each histogram: the Go and Node services do not write them.
disable_created_metrics()  # type: ignore[no-untyped-call]  # prometheus-client has no hint


def new_tracer_provider() -> TracerProvider:
    """Makes trace and span IDs. Without an exporter, spans end in memory."""
    return TracerProvider(resource=Resource.create({"service.name": SERVICE}))


def trace_requests(app: FastAPI, provider: TracerProvider, *, untraced: str = "") -> None:
    """Run each request inside a server span, except scrapes of /metrics and requests
    to paths starting with `untraced` (if given)."""
    excluded = [f"{METRICS_PATH}$"]
    if untraced:
        # Matched against scheme://host/path: anchored, so that only the path counts.
        excluded.append(f"^[a-z]+://[^/]*{untraced}")
    FastAPIInstrumentor.instrument_app(
        app,
        tracer_provider=provider,
        excluded_urls=",".join(excluded),
        # No extra span around each chunk of the answer: one span per request is enough.
        exclude_spans=["receive", "send"],
    )


def trace_calls(client: httpx.AsyncClient, provider: TracerProvider) -> None:
    """Give each call a client span, and send its traceparent with the request."""
    HTTPXClientInstrumentor.instrument_client(client, tracer_provider=provider)


class Metrics:
    """The service's Prometheus registry."""

    def __init__(self) -> None:
        self.registry = CollectorRegistry()
        self._duration = Histogram(
            "http_server_request_duration_seconds",
            "Time to answer a request, by method, route and status code.",
            ["method", "route", "status_code"],
            buckets=_BUCKETS,
            registry=self.registry,
        )
        # Memory and CPU (Linux only), and the Python runtime.
        ProcessCollector(registry=self.registry)
        PlatformCollector(registry=self.registry)
        GCCollector(registry=self.registry)

    def observe(self, method: str, route: str | None, status: int, seconds: float) -> None:
        """Count one answered request. `route` is None when no route matched."""
        method = method if method in _STANDARD_METHODS else "_OTHER"
        self._duration.labels(method, route or "", str(status)).observe(seconds)

    def render(self) -> bytes:
        return generate_latest(self.registry)
