"""Connections to Postgres, and the deadline on every database step (ADR 0015).

The database is reached through Toxiproxy, which can make it slow or cut it off. Every
transaction therefore runs under a deadline (DB_TIMEOUT_MS). When it passes, or the
connection fails, the step raises `DatabaseError`, which the API answers with 504 or 503
instead of letting the request hang.
"""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Literal

from sqlalchemy import exc as sa_exc
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from shop_orders.config import Settings

DatabaseFailure = Literal["timeout", "unavailable"]


class DatabaseError(Exception):
    """The database did not answer in time (`timeout`) or could not be used (`unavailable`)."""

    def __init__(self, reason: DatabaseFailure, detail: str) -> None:
        super().__init__(detail)
        self.reason: DatabaseFailure = reason


def create_engine(settings: Settings) -> AsyncEngine:
    return create_async_engine(
        settings.database_url,
        pool_size=settings.db_pool_size,
        max_overflow=0,  # a fixed number of connections: Postgres' limit is shared
        pool_pre_ping=True,  # test a pooled connection before use: Toxiproxy may have cut it
    )


def create_sessions(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    # expire_on_commit=False: an order stays readable after its transaction ends.
    return async_sessionmaker(engine, expire_on_commit=False)


class Database:
    """Opens transactions, each under the same deadline."""

    def __init__(self, sessions: async_sessionmaker[AsyncSession], timeout_ms: int) -> None:
        self._sessions = sessions
        self._timeout_s = timeout_ms / 1000

    @asynccontextmanager
    async def step(self) -> AsyncIterator[AsyncSession]:
        """One transaction: committed at the end of the block, rolled back on an error."""
        try:
            async with asyncio.timeout(self._timeout_s):
                async with self._sessions() as session, session.begin():
                    yield session
        except (TimeoutError, sa_exc.TimeoutError) as exc:
            # TimeoutError: the deadline passed. SQLAlchemy's: no free pooled connection.
            ms = round(self._timeout_s * 1000)
            raise DatabaseError("timeout", f"no answer from the database within {ms} ms") from exc
        except sa_exc.OperationalError as exc:
            # Refused, reset or closed connections. Other errors (a broken constraint, a
            # driver used the wrong way) are bugs: they stay unexpected and answer 500.
            raise DatabaseError("unavailable", _first_line(exc)) from exc


def _first_line(exc: sa_exc.DBAPIError) -> str:
    """The driver's message, without SQLAlchemy's SQL and background link."""
    return str(exc.orig).strip().splitlines()[0] if exc.orig else type(exc).__name__
