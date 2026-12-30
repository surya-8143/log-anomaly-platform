"""platform-api's HTTP app: signing in (/api/auth, ADR 0049), and the dashboard's data, read
from platform-db by any signed-in user (ADR 0051): /api/health and /api/scores, /api/logs
(ADR 0052), /api/templates, /api/anomalies, /api/incidents; the models, from MLflow's
registry (/api/models, ADR 0053), and their retraining (/api/retrainings, ADR 0108); chaos,
through chaos-controller (/api/chaos, ADR 0054); and the live feed, a WebSocket
(/api/ws/live, ADR 0056). Every route but the probes is under /api (ADR 0062). Errors are
problem details (ADR 0057); requests are rate-limited,
and other origins' pages may call it if CORS_ORIGINS names them (ADR 0058). /healthz and
/readyz for probes, metrics on a port of their own (ADR 0059). The OpenAPI page is
/api/docs."""

import asyncio
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from http import HTTPStatus
from typing import Literal

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from sqlalchemy import Engine, create_engine

from platform_api import (
    anomalies,
    chaos,
    detection,
    drift,
    errors,
    health,
    incidents,
    limits,
    live,
    logs,
    models,
    ready,
    retraining,
    templates,
)
from platform_api.auth import Services
from platform_api.auth import router as auth_router
from platform_api.config import PREFIX, Settings
from platform_api.controller import Controller
from platform_api.feed import Feed, KafkaFeed
from platform_api.metrics import RequestMetrics
from platform_api.registry import Registry
from platform_api.tokens import Tokens, wall_clock

CONNECT_TIMEOUT_S = 5  # to platform-db


def create_app(
    settings: Settings,
    engine: Engine | None = None,
    clock: Callable[[], datetime] = wall_clock,
    registry: Registry | None = None,
    controller: Controller | None = None,
    feed: Feed | None = None,
    ticks: Callable[[], float] = time.monotonic,
) -> FastAPI:
    """The app. Tests pass their own `engine`, `clock`, `registry`, `controller`, `feed`
    and `ticks` (the rate limits' clock); otherwise it opens its own pool to platform-db,
    as the API's role, its own clients of MLflow and chaos-controller, and its own Kafka
    reader for the live feed, and closes them at shutdown."""
    if settings.jwt_secret is None:
        raise ValueError("JWT_SECRET is not set")
    pool = engine or create_engine(
        settings.database_url,
        pool_pre_ping=True,
        connect_args={"connect_timeout": CONNECT_TIMEOUT_S},  # an unreachable host fails
    )
    tokens = Tokens(
        settings.jwt_secret.get_secret_value(),
        access_for=timedelta(minutes=settings.access_token_minutes),
        refresh_for=timedelta(days=settings.refresh_token_days),
        clock=clock,
    )
    models_from = registry or Registry(settings.registry_url, timeout_s=settings.registry_timeout_s)
    faults_by = controller or Controller(
        settings.chaos_url, settings.fault_token, timeout_s=settings.chaos_timeout_s
    )
    hub = live.Hub(settings.live_max_connections, settings.live_queue)
    items = feed or KafkaFeed(
        settings.kafka_brokers,
        {
            "logs": settings.live_logs_topic,
            "anomalies": settings.live_anomalies_topic,
            "incidents": settings.live_events_topic,
        },
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        hub.bind(asyncio.get_running_loop())
        items.start(hub.deliver)
        yield
        items.stop()
        if engine is None:
            pool.dispose()
        if registry is None:
            models_from.close()
        if controller is None:
            faults_by.close()

    app = FastAPI(
        title="platform-api",
        version="0.1.0",
        description="The dashboard's API over platform-db: sign-in, service health and "
        "scores, log search, templates, anomalies, incidents, models, chaos, and a live "
        f"feed over a WebSocket, {PREFIX}/ws/live (Phase 6). Every route but the probes"
        f" is under {PREFIX} (ADR 0062).",
        docs_url=f"{PREFIX}/docs",
        redoc_url=f"{PREFIX}/redoc",
        openapi_url=f"{PREFIX}/openapi.json",
        lifespan=lifespan,
    )
    limits.install(
        app,
        signing_in=limits.Limiter(settings.sign_in_per_minute, clock=ticks, name="sign_in"),
        using=limits.Limiter(settings.requests_per_minute, clock=ticks, name="requests"),
        tokens=tokens,
    )
    errors.install(app)  # after limits.install: the 429s become problems too
    app.add_middleware(RequestMetrics)  # outside the limits: their 429s counted too
    if settings.cors_origins:  # outside the limits, so that a 429 carries CORS too
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_origins,
            allow_credentials=True,  # the refresh cookie
            allow_methods=["GET", "POST"],
            allow_headers=["Authorization", "Content-Type"],
            expose_headers=["Retry-After"],
            max_age=600,
        )
    app.state.services = Services(settings, pool, tokens, models_from, faults_by)
    app.state.hub = hub
    # Each router's own prefix starts with PREFIX, so the route a request matched knows
    # its whole path, the label the metrics time it under (ADR 0059, 0062).
    app.include_router(auth_router)
    for reads in (
        health,
        logs,
        templates,
        anomalies,
        incidents,
        models,
        retraining,
        drift,
        chaos,
        detection,
        live,
    ):
        app.include_router(reads.router)

    @app.get("/healthz", tags=["health"])
    def healthz() -> dict[str, str]:
        """The process answers (liveness). Whether it can serve: /readyz."""
        return {"status": "ok"}

    wanted, names = ready.head(), ready.tables()

    @app.get(
        "/readyz",
        tags=["health"],
        responses={503: {"description": "Not ready: platform-db, or the API's migrations"}},
    )
    def readyz() -> Ready:
        """Whether the API can serve (ADR 0059): platform-db answers and the API's own
        migrations are all applied. Also: the other services' tables the API reads that
        are missing (only the routes reading them fail), and whether the live feed reads
        its topics (the REST routes work without it)."""
        found = ready.check(pool, wanted, names)
        if not found.ready:
            raise HTTPException(HTTPStatus.SERVICE_UNAVAILABLE, f"not ready: {found.reason}")
        return Ready(
            status="ready",
            migrations=found.migrations or "none",
            missing_tables=found.missing,
            live_feed="reading" if items.reading() else "waiting",
        )

    return app


class Ready(BaseModel):
    status: Literal["ready"]
    migrations: str = Field(description="The API's own revision, as the code needs it")
    missing_tables: list[str] = Field(
        description="Other services' tables the API reads that are not there yet (schema.name)"
    )
    live_feed: Literal["reading", "waiting"] = Field(
        description="waiting: for Redpanda or its topics (/api/ws/live sends nothing until then)"
    )
