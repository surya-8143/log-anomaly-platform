"""Fault hooks (ADR 0018): an admin API that makes this service misbehave on purpose, so
the chaos controller (task 5.1) can check that the detector notices.

GET    /admin/faults   the faults in force
PUT    /admin/faults   {"error_rate", "latency_ms", "leak_mb_per_s", "duration_s"}
DELETE /admin/faults   all off; leaked memory is freed
POST   /admin/crash    answers 202, then the process exits at once

The routes exist only when FAULT_TOKEN is set, and need "Authorization: Bearer <token>".
They are silent: not logged, traced or counted. A fault shows only through its symptoms,
as a real one would; the chaos controller records when it was on. Only a refused request
is logged, as a security warning.
"""

import asyncio
import hashlib
import hmac
import os
import random
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from py_common.logs import get_logger

logger = get_logger()

ADMIN_PREFIX = "/admin/"
# The leak stops there: a run on the laptop cannot eat all its memory. In a container,
# the memory limit (task 3.7) is reached first.
LEAK_CAP_MB = 512
# Time to send the 202 before the process ends.
CRASH_DELAY_S = 0.1
_MAX_BODY = 1 << 16
_MEGABYTE = 1 << 20


class InjectedError(Exception):
    """What an error fault fails with. It goes the same way as a bug."""

    def __init__(self) -> None:
        super().__init__("injected error (fault hook)")


class FaultSettings(BaseModel):
    """The faults to switch on; zero (or left out) switches one off. Strict: a number sent
    as text, or a misspelt field ("latency"), is refused rather than guessed at."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    error_rate: float = Field(default=0.0, ge=0, le=1)  # share of requests that fail with 500
    latency_ms: int = Field(default=0, ge=0, le=60_000)  # added before each request
    leak_mb_per_s: int = Field(default=0, ge=0, le=100)  # memory kept and never used
    duration_s: int | None = Field(default=None, ge=1, le=86_400)  # then off by themselves


class Faults:
    """The faults in force. Tests replace the clock, the random draw, the exit and the cap."""

    def __init__(
        self,
        *,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        draw: Callable[[], float] = random.random,
        exit_process: Callable[[int], None] = os._exit,
        leak_cap_mb: int = LEAK_CAP_MB,
    ) -> None:
        self.now = now
        self.draw = draw
        self.exit_process = exit_process
        self.leak_cap_mb = leak_cap_mb
        self._on = FaultSettings()
        self._expires: datetime | None = None
        self._leaked: list[bytes] = []  # one megabyte each

    def active(self) -> FaultSettings:
        """The faults in force, switched off first if their time is up."""
        self._expire()
        return self._on

    def apply(self, settings: FaultSettings) -> dict[str, Any]:
        self._on = settings.model_copy(update={"duration_s": None})
        self._expires = None
        if settings.duration_s is not None:
            self._expires = self.now() + timedelta(seconds=settings.duration_s)
        if settings.leak_mb_per_s == 0:
            self._leaked = []  # no leak any more: what it held is freed
        return self.state()

    def clear(self) -> dict[str, Any]:
        self._on = FaultSettings()
        self._expires = None
        self._leaked = []
        return self.state()

    def state(self) -> dict[str, Any]:
        """The answer of every /admin/faults request."""
        on = self.active()
        return {
            "error_rate": on.error_rate,
            "latency_ms": on.latency_ms,
            "leak_mb_per_s": on.leak_mb_per_s,
            "leaked_mb": len(self._leaked),
            "expires_at": None if self._expires is None else _utc_text(self._expires),
        }

    def grow(self) -> None:
        """Add one second of leak, up to the cap. Each megabyte is filled with ones, so it
        really occupies memory (an untouched allocation may not)."""
        megabytes = min(self.active().leak_mb_per_s, self.leak_cap_mb - len(self._leaked))
        self._leaked.extend(b"\x01" * _MEGABYTE for _ in range(max(megabytes, 0)))

    def _expire(self) -> None:
        if self._expires is not None and self.now() >= self._expires:
            self.clear()


async def leak_loop(faults: Faults, every_s: float = 1.0) -> None:
    """Grow the leak once every `every_s` seconds (one second in the service, the leak's
    unit), until cancelled."""
    while True:
        await asyncio.sleep(every_s)
        faults.grow()


def fault_dependency(faults: Faults) -> Callable[[], Any]:
    """A FastAPI dependency for the shop's routes (not the probes or /metrics): first the
    latency, then perhaps an error. It runs after routing, so the request's log line and
    metric keep their route, as a real failure's would."""

    async def apply_faults() -> None:
        on = faults.active()
        if on.latency_ms > 0:
            await asyncio.sleep(on.latency_ms / 1000)
        if on.error_rate > 0 and faults.draw() < on.error_rate:
            raise InjectedError

    return apply_faults


class AdminHooks:
    """Answers /admin/... behind the token, before the request log middleware sees it.
    Every other request passes through."""

    def __init__(self, app: ASGIApp, faults: Faults, token: str) -> None:
        self.app = app
        self.faults = faults
        self._token = hashlib.sha256(token.encode()).digest()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not scope["path"].startswith(ADMIN_PREFIX):
            await self.app(scope, receive, send)
            return
        response = await self._answer(scope, receive)
        await response(scope, receive, send)

    async def _answer(self, scope: Scope, receive: Receive) -> JSONResponse:
        method, path = scope["method"], scope["path"]
        if reason := self._refusal(scope):
            logger.warning("admin request refused", method=method, path=path, reason=reason)
            return JSONResponse(
                {"error": "unauthorized", "message": "a valid admin token is required"},
                status_code=401,
                headers={"WWW-Authenticate": 'Bearer realm="shop-admin"'},
            )
        match method, path:
            case "GET", "/admin/faults":
                return JSONResponse(self.faults.state())
            case "PUT", "/admin/faults":
                return await self._put(receive)
            case "DELETE", "/admin/faults":
                return JSONResponse(self.faults.clear())
            case "POST", "/admin/crash":
                # Ends the process without a word, as a real crash would.
                asyncio.get_running_loop().call_later(CRASH_DELAY_S, self.faults.exit_process, 1)
                return JSONResponse({"status": "crashing"}, status_code=202)
        return _problem(404, "not_found", f"no route for {method} {path}")

    def _refusal(self, scope: Scope) -> str | None:
        """None when the token is right. Both sides are hashed first, so the comparison
        takes the same time whatever the length."""
        given = ""
        for name, value in scope["headers"]:
            if name == b"authorization":
                given = value.decode("latin-1")
        scheme, _, token = given.partition(" ")
        if scheme != "Bearer" or not token:
            return "no_token"
        if not hmac.compare_digest(hashlib.sha256(token.encode()).digest(), self._token):
            return "wrong_token"
        return None

    async def _put(self, receive: Receive) -> JSONResponse:
        body = await _read_body(receive)
        if body is None:
            return _problem(400, "invalid_request", "the body is larger than 64 KB")
        try:
            settings = FaultSettings.model_validate_json(body)
        except ValidationError as exc:
            first = exc.errors()[0]
            where = ".".join(str(part) for part in first["loc"])
            message = f"{where}: {first['msg']}" if where else first["msg"]
            return _problem(400, "invalid_request", message)
        return JSONResponse(self.faults.apply(settings))


async def _read_body(receive: Receive) -> bytes | None:
    """The request body, or None past 64 KB."""
    body = b""
    while True:
        message = await receive()
        chunk: bytes = message.get("body", b"")
        body += chunk
        if len(body) > _MAX_BODY:
            return None
        if not message.get("more_body", False):
            return body


def _utc_text(moment: datetime) -> str:
    """2026-12-15T10:01:00.000Z, as the other services write it."""
    return moment.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _problem(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse({"error": code, "message": message}, status_code=status)
