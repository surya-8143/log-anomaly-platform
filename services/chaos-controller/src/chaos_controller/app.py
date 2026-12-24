"""The controller's HTTP API. JSON in and out; errors answer {"error", "message"}.

GET  /healthz             the process answers
GET  /metrics             Prometheus metrics: chaos_faults_total, chaos_fault_active,
                          chaos_campaigns_total, chaos_campaign_active
GET  /scenarios           the named faults, with their targets and defaults
POST /faults              start one: {"scenario": "db_outage", "duration_s": 60}
GET  /faults              the latest faults, newest first (?limit=20)
GET  /faults/{id}         one fault: its ground-truth window and status
POST /faults/{id}/stop    heal it now
POST /campaigns           start one: {"count": 6, "gap_min_s": 300, "gap_max_s": 600,
                          "scenarios": [...], "duration_s": null, "seed": null}
GET  /campaigns           the latest campaigns, newest first (?limit=20)
GET  /campaigns/{id}      one campaign, its plan and its faults so far
POST /campaigns/{id}/stop end it now, healing its fault if one is in place

Every route but /healthz and /metrics needs "Authorization: Bearer <FAULT_TOKEN>".
"""

import hashlib
import hmac
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated, Any, Self

from fastapi import Depends, FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from pydantic import BaseModel, ConfigDict, Field, model_validator
from starlette.exceptions import HTTPException

from chaos_controller.backend import DockerBackend, KubernetesBackend
from chaos_controller.campaigns import SEED_LIMIT, Campaigns
from chaos_controller.config import Settings
from chaos_controller.faults import BusyError, NotRunningError, Runner
from chaos_controller.scenarios import SCENARIOS, Targets
from chaos_controller.store import Store
from chaos_controller.targets import Hooks, TargetError, Toxiproxy
from py_common.logs import get_logger

logger = get_logger()

MAX_DURATION_S = 3_600
MAX_CAMPAIGN_FAULTS = 100
MAX_GAP_S = 3_600


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


class FaultRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    scenario: str
    duration_s: int | None = Field(default=None, ge=1, le=MAX_DURATION_S)


class CampaignRequest(BaseModel):
    """The defaults give each of the six scenarios one turn, with 5 to 10 quiet minutes
    around each: about an hour."""

    model_config = ConfigDict(extra="forbid", strict=True)

    count: int = Field(default=6, ge=1, le=MAX_CAMPAIGN_FAULTS)
    gap_min_s: int = Field(default=300, ge=1, le=MAX_GAP_S)
    gap_max_s: int = Field(default=600, ge=1, le=MAX_GAP_S)
    scenarios: list[str] | None = Field(default=None, min_length=1)  # default: all
    duration_s: int | None = Field(default=None, ge=1, le=MAX_DURATION_S)  # for every fault
    seed: int | None = Field(default=None, ge=0, lt=SEED_LIMIT)

    @model_validator(mode="after")
    def gaps_in_order(self) -> Self:
        if self.gap_min_s > self.gap_max_s:
            raise ValueError("gap_min_s must not be above gap_max_s")
        return self


def real_targets(settings: Settings) -> Targets:
    """Toxiproxy, the three shop services' hooks and what can crash them, from the settings."""
    token = settings.fault_token.get_secret_value()
    return Targets(
        toxiproxy=Toxiproxy(settings.toxiproxy_url, settings.toxiproxy_proxy),
        hooks={
            "shop-storefront": Hooks("shop-storefront", settings.storefront_url, token),
            "shop-orders": Hooks("shop-orders", settings.orders_url, token),
            "shop-payments": Hooks("shop-payments", settings.payments_url, token),
        },
        backend=KubernetesBackend(settings.kubernetes_url, settings.shop_namespace)
        if settings.kubernetes_url
        else DockerBackend(settings.compose_project),
    )


def create_app(settings: Settings, targets: Targets | None = None) -> FastAPI:
    """The API. Tests pass their own `targets` (fakes, or a test Toxiproxy)."""
    token_digest = hashlib.sha256(settings.fault_token.get_secret_value().encode()).digest()
    state: dict[str, Any] = {}

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        used = targets or real_targets(settings)
        store = Store(settings.database_url)
        runner = Runner(SCENARIOS, used, store)
        campaigns = Campaigns(runner, store)
        await campaigns.abort_leftovers()
        await runner.heal_leftovers()
        state["runner"], state["campaigns"] = runner, campaigns
        logger.info("controller started", database=settings.database_for_logs)
        try:
            yield
        finally:
            await campaigns.close()
            await runner.close()
            store.close()
            if targets is None:  # made here, so closed here
                await used.toxiproxy.close()
                for hooks in used.hooks.values():
                    await hooks.close()
                used.backend.close()

    app = FastAPI(title="chaos-controller", lifespan=lifespan, docs_url=None, redoc_url=None)

    def runner() -> Runner:
        used: Runner = state["runner"]
        return used

    def campaigns() -> Campaigns:
        used: Campaigns = state["campaigns"]
        return used

    RunnerDep = Annotated[Runner, Depends(runner)]  # noqa: N806 (a type, local to the app)
    CampaignsDep = Annotated[Campaigns, Depends(campaigns)]  # noqa: N806 (as RunnerDep)

    def authorized(request: Request) -> None:
        header = request.headers.get("authorization", "")
        scheme, _, given = header.partition(" ")
        digest = hashlib.sha256(given.encode()).digest()
        if scheme.lower() != "bearer" or not hmac.compare_digest(digest, token_digest):
            raise ApiError(401, "unauthorized", "send Authorization: Bearer <FAULT_TOKEN>")

    @app.exception_handler(ApiError)
    async def api_error(_: Request, exc: ApiError) -> JSONResponse:
        headers = {"WWW-Authenticate": 'Bearer realm="chaos"'} if exc.status == 401 else None
        return JSONResponse(
            {"error": exc.code, "message": exc.message}, status_code=exc.status, headers=headers
        )

    @app.exception_handler(RequestValidationError)
    async def invalid(_: Request, exc: RequestValidationError) -> JSONResponse:
        problems = "; ".join(
            f"{'.'.join(map(str, error['loc'][1:])) or 'body'}: {error['msg']}"
            for error in exc.errors()
        )
        return JSONResponse({"error": "invalid_request", "message": problems}, status_code=400)

    @app.exception_handler(HTTPException)
    async def http_error(_: Request, exc: HTTPException) -> JSONResponse:
        code = "not_found" if exc.status_code == 404 else "http_error"
        return JSONResponse({"error": code, "message": str(exc.detail)}, exc.status_code)

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/metrics")
    async def metrics() -> Response:
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    @app.get("/scenarios", dependencies=[Depends(authorized)])
    async def scenarios() -> list[dict[str, Any]]:
        return [
            {
                "name": scenario.name,
                "target": scenario.target,
                "description": scenario.description,
                "duration_s": scenario.duration_s,
                "params": scenario.params,
            }
            for scenario in SCENARIOS.values()
        ]

    @app.post("/faults", status_code=201, dependencies=[Depends(authorized)])
    async def start(body: FaultRequest, run: RunnerDep) -> dict[str, Any]:
        if body.scenario not in run.scenarios:
            known = ", ".join(run.scenarios)
            raise ApiError(400, "unknown_scenario", f"{body.scenario!r}; known: {known}")
        try:
            fault = await run.start(body.scenario, body.duration_s)
        except BusyError as exc:
            raise ApiError(409, "busy", str(exc)) from exc
        except TargetError as exc:
            raise ApiError(502, "target_failed", str(exc)) from exc
        return fault.as_json()

    @app.get("/faults", dependencies=[Depends(authorized)])
    async def recent(
        run: RunnerDep, limit: Annotated[int, Query(ge=1, le=500)] = 20
    ) -> list[dict[str, Any]]:
        return [fault.as_json() for fault in await run.recent(limit)]

    @app.get("/faults/{fault_id}", dependencies=[Depends(authorized)])
    async def one(fault_id: int, run: RunnerDep) -> dict[str, Any]:
        fault = await run.get(fault_id)
        if fault is None:
            raise ApiError(404, "not_found", f"no fault {fault_id}")
        return fault.as_json()

    @app.post("/faults/{fault_id}/stop", dependencies=[Depends(authorized)])
    async def stop(fault_id: int, run: RunnerDep) -> dict[str, Any]:
        if await run.get(fault_id) is None:
            raise ApiError(404, "not_found", f"no fault {fault_id}")
        try:
            fault = await run.stop(fault_id)
        except NotRunningError as exc:
            raise ApiError(409, "not_running", str(exc)) from exc
        return fault.as_json()

    @app.post("/campaigns", status_code=201, dependencies=[Depends(authorized)])
    async def start_campaign(body: CampaignRequest, run: CampaignsDep) -> dict[str, Any]:
        unknown = sorted(set(body.scenarios or ()) - set(SCENARIOS))
        if unknown:
            known = ", ".join(SCENARIOS)
            raise ApiError(400, "unknown_scenario", f"{', '.join(unknown)}; known: {known}")
        try:
            campaign = await run.start(
                body.count,
                body.gap_min_s,
                body.gap_max_s,
                scenarios=body.scenarios,
                duration_s=body.duration_s,
                seed=body.seed,
            )
        except BusyError as exc:
            raise ApiError(409, "busy", str(exc)) from exc
        return campaign.as_json()

    @app.get("/campaigns", dependencies=[Depends(authorized)])
    async def recent_campaigns(
        run: CampaignsDep, limit: Annotated[int, Query(ge=1, le=500)] = 20
    ) -> list[dict[str, Any]]:
        return [campaign.as_json() for campaign in await run.recent(limit)]

    @app.get("/campaigns/{campaign_id}", dependencies=[Depends(authorized)])
    async def one_campaign(campaign_id: int, run: CampaignsDep) -> dict[str, Any]:
        campaign = await run.get(campaign_id)
        if campaign is None:
            raise ApiError(404, "not_found", f"no campaign {campaign_id}")
        faults = [fault.as_json() for fault in await run.faults_of(campaign_id)]
        return {**campaign.as_json(), "faults": faults}

    @app.post("/campaigns/{campaign_id}/stop", dependencies=[Depends(authorized)])
    async def stop_campaign(campaign_id: int, run: CampaignsDep) -> dict[str, Any]:
        if await run.get(campaign_id) is None:
            raise ApiError(404, "not_found", f"no campaign {campaign_id}")
        try:
            campaign = await run.stop(campaign_id)
        except NotRunningError as exc:
            raise ApiError(409, "not_running", str(exc)) from exc
        return campaign.as_json()

    return app
