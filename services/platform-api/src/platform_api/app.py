"""platform-api's HTTP app: signing in (/auth, ADR 0049), and the dashboard's data, read
from platform-db by any signed-in user (ADR 0051): /health and /scores, /logs (ADR 0052),
/templates, /anomalies, /incidents; the models, from MLflow's registry (/models, ADR
0053); chaos, through chaos-controller (/chaos, ADR 0054); and the live feed, a
WebSocket (/ws/live, ADR 0056). Errors are problem details (ADR 0057); requests are
rate-limited, and other origins' pages may call it if CORS_ORIGINS names them (ADR
0058). The OpenAPI page is /docs."""

import asyncio
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import datetime, timedelta

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import Engine, create_engine

from platform_api import (
    anomalies,
    chaos,
    errors,
    health,
    incidents,
    limits,
    live,
    logs,
    models,
    templates,
)
from platform_api.auth import Services
from platform_api.auth import router as auth_router
from platform_api.config import Settings
from platform_api.controller import Controller
from platform_api.feed import Feed, KafkaFeed
from platform_api.registry import Registry
from platform_api.tokens import Tokens, wall_clock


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
    pool = engine or create_engine(settings.database_url, pool_pre_ping=True)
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
        "feed over a WebSocket, /ws/live (Phase 6).",
        lifespan=lifespan,
    )
    limits.install(
        app,
        signing_in=limits.Limiter(settings.sign_in_per_minute, clock=ticks),
        using=limits.Limiter(settings.requests_per_minute, clock=ticks),
        tokens=tokens,
    )
    errors.install(app)  # after limits.install: the 429s become problems too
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
    app.include_router(auth_router)
    for reads in (health, logs, templates, anomalies, incidents, models, chaos, live):
        app.include_router(reads.router)

    @app.get("/healthz", tags=["health"])
    def healthz() -> dict[str, str]:
        """The process answers. (Readiness, with the database, comes with task 6.5.)"""
        return {"status": "ok"}

    return app
