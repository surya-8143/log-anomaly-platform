"""Traces and metrics (ADR 0017): one trace from the caller through orders to payments,
trace IDs in the log lines, and RED metrics at /metrics."""

import re

from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import SpanKind

from orders_testing import Database, an_order, log_line, running_shop

# A traceparent header as the storefront sends it: version, trace ID, parent span, flags.
CALLER_TRACE = "4bf92f3577b34da6a3ce929d0e0e4736"
CALLER_SPAN = "00f067aa0ba902b7"
TRACEPARENT = f"00-{CALLER_TRACE}-{CALLER_SPAN}-01"
TRACEPARENT_FORMAT = re.compile(r"^00-([0-9a-f]{32})-([0-9a-f]{16})-0[01]$")
TRACE_ID = re.compile(r"^[0-9a-f]{32}$")


def test_an_order_carries_the_callers_trace_on_to_payments(database: Database) -> None:
    with running_shop(database) as shop:
        shop.http.post("/orders", json=an_order(), headers={"traceparent": TRACEPARENT})

        completed = log_line(shop.lines, msg="request completed", route="/orders")
        paid = log_line(shop.lines, msg="order paid")
        assert completed["trace_id"] == paid["trace_id"] == CALLER_TRACE
        assert completed["span_id"] == paid["span_id"] != CALLER_SPAN  # orders' own span
        # Authorize and capture each send the trace on, from their own client span.
        sent = [TRACEPARENT_FORMAT.match(h["traceparent"]) for h in shop.payments.headers]
        assert [match and match[1] for match in sent] == [CALLER_TRACE, CALLER_TRACE]
        parents = {match[2] for match in sent if match}
        assert len(parents) == 2
        assert completed["span_id"] not in parents


def test_spans_are_named_after_the_route_and_linked(database: Database) -> None:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    with running_shop(database, tracer_provider=provider) as shop:
        shop.http.post("/orders", json=an_order(), headers={"traceparent": TRACEPARENT})
        shop.http.get("/metrics")  # not traced
        log_line(shop.lines, msg="request completed", route="/orders")

    spans = exporter.get_finished_spans()  # all ended: the server has stopped
    [server] = [span for span in spans if span.kind == SpanKind.SERVER]
    assert server.name == "POST /orders"
    assert server.parent is not None
    assert server.parent.span_id == int(CALLER_SPAN, 16)
    assert server.parent.is_remote
    clients = [span for span in spans if span.kind == SpanKind.CLIENT]
    assert len(clients) == 2
    assert all(c.parent and c.parent.span_id == server.context.span_id for c in clients)


def test_each_request_without_a_trace_starts_one(database: Database) -> None:
    with running_shop(database) as shop:
        shop.http.get("/healthz", headers={"x-request-id": "first"})
        shop.http.get("/healthz", headers={"x-request-id": "second", "traceparent": "00-bad-01"})

        first = log_line(shop.lines, msg="request completed", request_id="first")
        second = log_line(shop.lines, msg="request completed", request_id="second")
        assert TRACE_ID.match(first["trace_id"])
        assert TRACE_ID.match(second["trace_id"])
        assert first["trace_id"] != second["trace_id"]


def test_lines_outside_a_request_have_no_trace(database: Database) -> None:
    with running_shop(database) as shop:
        started = log_line(shop.lines, msg="orders started")

        assert "trace_id" not in started
        assert "span_id" not in started


def test_metrics_count_requests_by_route(database: Database) -> None:
    with running_shop(database) as shop:
        order = shop.http.post("/orders", json=an_order()).json()
        shop.http.get(f"/orders/{order['order_id']}")
        shop.http.get("/basket")
        shop.http.request("BREW", "/orders")
        log_line(shop.lines, msg="request completed", status_code=405)  # counted before logged
        shop.http.get("/metrics")  # neither counted nor logged: the next scrape shows it

        response = shop.http.get("/metrics")

        assert response.headers["content-type"].startswith("text/plain")
        text = response.text
        histogram = "http_server_request_duration_seconds"
        for line in [
            f'{histogram}_count{{method="POST",route="/orders",status_code="201"}} 1.0',
            f'{histogram}_count{{method="GET",route="/orders/{{order_id}}",status_code="200"}} 1.0',
            f'{histogram}_count{{method="GET",route="",status_code="404"}} 1.0',
            f'{histogram}_count{{method="_OTHER",route="/orders",status_code="405"}} 1.0',
            f'{histogram}_bucket{{le="0.005",method="POST",route="/orders",status_code="201"}}',
            "python_info{",
        ]:
            assert line in text
        assert 'route="/metrics"' not in text
        assert "_created" not in text
        assert all(line.get("route") != "/metrics" for line in shop.lines())
