"""platform-api's Prometheus metrics (ADR 0059), served on :METRICS_PORT/metrics, a port
of their own: the API's own port will be public (Phase 11), the metrics are not.

The requests: ADR 0017's histogram, the same as every service's, so one RED query reads
them all. `route` is the route template, never the path itself
(`/api/incidents/{incident_id}`, not each ID), and empty when no route answered (a 404, a
rate limit's 429). CORS preflights and the WebSocket are not counted. Then the API's
own: what the rate limits refused, and the live feed (ADR 0056): dashboards connected,
messages read, frames dropped for dashboards behind.
"""

from __future__ import annotations

import time

from prometheus_client import Counter, Gauge, Histogram
from starlette.types import ASGIApp, Message, Receive, Scope, Send

# ADR 0017: the name, labels and buckets (5 ms to 10 s) of the shop services' histogram.
REQUESTS = Histogram(
    "http_server_request_duration_seconds",
    "Time to answer a request, by method, route and status code.",
    ["method", "route", "status_code"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10),
)
# Any other method is counted as _OTHER (OpenTelemetry's name), so that made-up methods
# cannot add time series. A path cannot either: `route` is the template or empty.
STANDARD_METHODS = frozenset(
    {"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "CONNECT", "TRACE"}
)
RATE_LIMITED = Counter(
    "platform_api_rate_limited_total",
    "Requests refused by a rate limit (ADR 0058): sign_in (/api/auth, per address) or requests",
    ["limit"],
)
DASHBOARDS = Gauge("platform_api_live_dashboards", "Dashboards connected to /api/ws/live now")
LIVE_MESSAGES = Counter(
    "platform_api_live_messages_total",
    "Messages the live feed read, by channel and outcome: framed (sent to the dashboards that"
    " want it), skipped (not for people) or broken (breaks its contract: a bug upstream)",
    ["channel", "outcome"],
)
MISSED_FRAMES = Counter(
    "platform_api_live_missed_frames_total",
    "Frames dropped for dashboards too far behind (each was told how many: `missed`)",
)


class RequestMetrics:
    """ASGI middleware: times each HTTP request, by the route template routing leaves in
    the scope (`scope["route"]`, Starlette's and FastAPI's)."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        status = 500  # unless an answer starts: an exception escaping is a 500
        started = time.perf_counter()

        async def sending(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, sending)
        finally:
            route = str(getattr(scope.get("route"), "path", None) or "")
            method = scope["method"] if scope["method"] in STANDARD_METHODS else "_OTHER"
            REQUESTS.labels(method, route, str(status)).observe(time.perf_counter() - started)
