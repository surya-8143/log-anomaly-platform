"""Rate limits (ADR 0058): a client that asks too often is answered 429 Too Many
Requests, a problem (ADR 0057) with Retry-After.

| Requests                                 | Counted per          | At most, a minute   |
| ---------------------------------------- | -------------------- | ------------------- |
| `/api/auth/...`: sign-in, demo, refresh  | the client's address | SIGN_IN_PER_MINUTE  |
| any other, with a good access token      | the user             | REQUESTS_PER_MINUTE |
| any other, without one                   | the client's address | REQUESTS_PER_MINUTE |

Not counted: `/healthz`, `/readyz` and `/metrics` (probes and Prometheus), CORS
preflights (answered before this), and the WebSocket, which has limits of its own (ADR
0056). A refused request is not counted either: asking again sooner does not push the
next chance further away.

**The count** (`Limiter`) is a sliding window of one minute, estimated from two fixed
minutes: this one's requests, plus last minute's weighted by how much of it the sliding
window still covers. Three numbers per key, whatever its rate, so a flood of addresses
costs little memory; the oldest keys are dropped past MAX_KEYS. The counts are this
process's own, in memory: one API process serves the dashboards, and a restart starts
them afresh.

The client's address is uvicorn's: behind a proxy, set FORWARDED_ALLOW_IPS to the
proxy's address, and uvicorn takes the client's from X-Forwarded-For.
"""

from __future__ import annotations

import math
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from fastapi import FastAPI
from starlette.datastructures import Headers
from starlette.types import ASGIApp, Receive, Scope, Send

from platform_api.config import PREFIX
from platform_api.errors import problem
from platform_api.metrics import RATE_LIMITED
from platform_api.tokens import InvalidTokenError, Tokens
from py_common.logs import get_logger

logger = get_logger()

NOT_COUNTED = frozenset({"/healthz", "/readyz", "/metrics"})
AUTH = f"{PREFIX}/auth"  # counted per address: the sign-in routes
MAX_KEYS = 50_000
TOO_MANY = "Too many requests: wait as long as Retry-After says"


@dataclass(slots=True)
class _Count:
    minute: int  # which fixed window: time // window
    now: int  # requests counted in it
    before: int  # in the one before


class Limiter:
    """At most `limit` requests per key in any `window_s` (estimated, see the module)."""

    def __init__(
        self,
        limit: int,
        window_s: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
        max_keys: int = MAX_KEYS,
        name: str = "requests",
    ) -> None:
        self.name = name  # metrics.RATE_LIMITED's label
        self.limit = limit
        self.window_s = window_s
        self._clock = clock
        self.max_keys = max_keys
        self._counts: dict[str, _Count] = {}  # the least recently used first

    def take(self, key: str) -> float | None:
        """Counts one request of `key`: None. Or refuses it, and gives the seconds until
        one would be counted, if none is asked for meanwhile."""
        now = self._clock()
        minute, into = divmod(now, self.window_s)
        count = self._counts.pop(key, None) or _Count(int(minute), 0, 0)
        self._counts[key] = count  # now the most recently used
        if count.minute != minute:  # a new window: the last one is the one before, or none
            count.before = count.now if count.minute == minute - 1 else 0
            count.now = 0
            count.minute = int(minute)
        left = 1 - into / self.window_s  # how much of the window before is still in
        if count.before * left + count.now + 1 <= self.limit:
            count.now += 1
            self._forget_oldest()
            return None
        return self._wait(count, into)

    def _wait(self, count: _Count, into: float) -> float:
        """The seconds until before * left + now + 1 <= limit again, nothing else asked."""
        room = self.limit - 1
        if count.now <= room:  # within this window, as the one before fades out
            fade = 1 - (room - count.now) / count.before  # count.before > 0 here
            return max(0.0, fade * self.window_s - into)
        # In the next one: this one's requests become those before, and fade out.
        fade = 1 - room / count.now
        return (self.window_s - into) + fade * self.window_s

    def _forget_oldest(self) -> None:
        while len(self._counts) > self.max_keys:
            del self._counts[next(iter(self._counts))]


class RateLimits:
    """ASGI middleware: counts each HTTP request, and answers 429 past its limit."""

    def __init__(self, app: ASGIApp, signing_in: Limiter, using: Limiter, tokens: Tokens) -> None:
        self.app = app
        self.signing_in = signing_in
        self.using = using
        self.tokens = tokens
        self._refusing: set[str] = set()  # keys refused since their last counted request

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"] in NOT_COUNTED:
            await self.app(scope, receive, send)
            return
        limiter, key = self._counted(scope)
        wait_s = limiter.take(key)
        if wait_s is None:
            self._refusing.discard(key)
            await self.app(scope, receive, send)
            return
        RATE_LIMITED.labels(limiter.name).inc()
        if key not in self._refusing:  # once per run of refusals, not for each
            if len(self._refusing) >= MAX_KEYS:
                self._refusing.clear()
            self._refusing.add(key)
            logger.warning("rate limited", who=key, limit=limiter.limit)
        seconds = max(1, math.ceil(wait_s))
        answer = problem(
            429, f"too many requests: try again in {seconds} s", {"Retry-After": str(seconds)}
        )
        await answer(scope, receive, send)

    def _counted(self, scope: Scope) -> tuple[Limiter, str]:
        client = scope.get("client")
        address = f"address {client[0] if client else 'unknown'}"
        path: str = scope["path"]
        if path == AUTH or path.startswith(f"{AUTH}/"):
            return self.signing_in, address
        user_id = self._user_id(scope)
        return self.using, address if user_id is None else f"user {user_id}"

    def _user_id(self, scope: Scope) -> int | None:
        scheme, _, token = Headers(scope=scope).get("authorization", "").partition(" ")
        if scheme.lower() != "bearer" or not token:
            return None
        try:
            return self.tokens.read_access(token).user_id
        except InvalidTokenError:
            return None


def install(app: FastAPI, signing_in: Limiter, using: Limiter, tokens: Tokens) -> None:
    """Counts `app`'s requests, and lists the 429 of every counted route in its OpenAPI
    document. Before errors.install, which then makes the 429s problems too."""
    app.add_middleware(RateLimits, signing_in=signing_in, using=using, tokens=tokens)
    build = app.openapi

    def document() -> dict[str, Any]:
        if app.openapi_schema is None:
            for path, operations in build().get("paths", {}).items():
                if path in NOT_COUNTED:
                    continue
                for operation in operations.values():
                    operation.setdefault("responses", {})["429"] = {"description": TOO_MANY}
        return app.openapi_schema or {}

    app.openapi = document  # type: ignore[method-assign]
