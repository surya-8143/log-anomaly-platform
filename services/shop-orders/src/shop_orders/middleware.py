"""One flat log line per request, and a JSON 500 for a bug (ADR 0014).

A plain ASGI middleware: it sees every request before FastAPI does and the answer's
status code on its way out.
"""

import time
import uuid

import structlog
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from py_common.logs import get_logger

logger = get_logger()

# A caller's request ID is kept when it looks like one; anything longer is replaced.
_MAX_REQUEST_ID = 128


class RequestLogMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":  # lifespan events pass through
            await self.app(scope, receive, send)
            return

        started = time.perf_counter()
        status = 500
        answered = False

        async def send_and_note_status(message: Message) -> None:
            nonlocal status, answered
            if message["type"] == "http.response.start":
                status = message["status"]
                answered = True
            await send(message)

        with structlog.contextvars.bound_contextvars(request_id=_request_id(scope)):
            try:
                await self.app(scope, receive, send_and_note_status)
            except Exception as exc:
                logger.error("unexpected error", err=exc)
                if answered:  # too late to answer differently
                    raise
                response = JSONResponse(
                    {"error": "internal", "message": "something went wrong"}, status_code=500
                )
                await response(scope, receive, send_and_note_status)
            finally:
                route = scope.get("route")  # set by the router when a route matched
                fields = {
                    "method": scope["method"],
                    "route": getattr(route, "path", None),  # the pattern: /orders/{order_id}
                    "status_code": status,
                    "duration_ms": round((time.perf_counter() - started) * 1000, 2),
                }
                # 5xx means the shop failed; a 4xx is the client's mistake and stays at info.
                if status >= 500:
                    logger.error("request completed", **fields)
                else:
                    logger.info("request completed", **fields)


def _request_id(scope: Scope) -> str:
    headers: list[tuple[bytes, bytes]] = scope["headers"]
    for name, value in headers:
        if name == b"x-request-id":
            text = value.decode("latin-1")
            if 0 < len(text) <= _MAX_REQUEST_ID:
                return text
    return str(uuid.uuid4())
