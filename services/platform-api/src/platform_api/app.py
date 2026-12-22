"""platform-api's HTTP app: signing in (/auth, ADR 0049), and the dashboard's data, read
from platform-db by any signed-in user (ADR 0051): /health and /scores, /logs (ADR 0052),
/templates, /anomalies, /incidents; and the models, from MLflow's registry (/models, ADR
0053). The OpenAPI page is /docs."""

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import datetime, timedelta

from fastapi import FastAPI
from sqlalchemy import Engine, create_engine

from platform_api import anomalies, health, incidents, logs, models, templates
from platform_api.auth import Services
from platform_api.auth import router as auth_router
from platform_api.config import Settings
from platform_api.registry import Registry
from platform_api.tokens import Tokens, wall_clock


def create_app(
    settings: Settings,
    engine: Engine | None = None,
    clock: Callable[[], datetime] = wall_clock,
    registry: Registry | None = None,
) -> FastAPI:
    """The app. Tests pass their own `engine`, `clock` and `registry`; otherwise it opens
    its own pool to platform-db, as the API's role, and its own client of MLflow, and
    closes both at shutdown."""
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

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        if engine is None:
            pool.dispose()
        if registry is None:
            models_from.close()

    app = FastAPI(
        title="platform-api",
        version="0.1.0",
        description="The dashboard's API over platform-db: sign-in, service health and "
        "scores, log search, templates, anomalies, incidents and models; chaos next "
        "(Phase 6).",
        lifespan=lifespan,
    )
    app.state.services = Services(settings, pool, tokens, models_from)
    app.include_router(auth_router)
    for reads in (health, logs, templates, anomalies, incidents, models):
        app.include_router(reads.router)

    @app.get("/healthz", tags=["health"])
    def healthz() -> dict[str, str]:
        """The process answers. (Readiness, with the database, comes with task 6.5.)"""
        return {"status": "ok"}

    return app
