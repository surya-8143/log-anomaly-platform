"""The models (ADR 0053): what MLflow's registry holds, and what the detector ran.

- **GET /api/models:** every registered model, by name, with its aliases and `champion`,
  the version the alias says should run. Its versions come newest first, each with:
  - the aliases on it;
  - `metrics`, the tags of its evaluation (`val_*`, `test_*`, `dev_*`) as logad wrote
    them;
  - its other tags.

  `running` is what the detector judges with, from the detector's own events (ADR
  0046): the version it last loaded, took from its cache or swapped in. It is null for
  a model the detector never ran: the HDFS models are the benchmark's, not the shop's.
  503 if MLflow cannot be asked.
- **GET /api/model-events:** what happened to the models, the newest first, in keyset pages,
  by model and kind: what the detector ran (loaded, cached, swapped, refused), and the way of
  a new version (ADR 0106): its exam (passed, rejected), its trial beside the champion
  (shadow) and what came of it (promoted, dropped).
"""

from http import HTTPStatus
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, TypeAdapter
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import distinct_on

from platform_api.auth import Needs, signed_in
from platform_api.config import PREFIX
from platform_api.reading import DEFAULT_LIMIT, Cursor, Limit, Utc, decode, page
from platform_api.registry import RegistryError, Version
from platform_api.sources import model_events
from py_common.logs import get_logger

logger = get_logger()

router = APIRouter(prefix=PREFIX, tags=["models"], dependencies=[Depends(signed_in)])

EventKind = Literal[
    "loaded", "cached", "swapped", "refused",
    "passed", "rejected", "shadow", "promoted", "dropped",
]  # fmt: skip
Took = Literal["loaded", "cached", "swapped"]
TOOK: tuple[Took, ...] = ("loaded", "cached", "swapped")  # a version that then judged
CHAMPION = "champion"
METRICS = ("val_", "test_", "dev_")  # the tags of a version's evaluation
_AFTER = TypeAdapter(tuple[int])


class ModelVersion(BaseModel):
    version: int
    created_at: Utc
    status: str = Field(description="READY once registered")
    description: str | None
    run_id: str | None
    aliases: list[str] = Field(description="The registered model's aliases on this version")
    metrics: dict[str, str] = Field(description="Its evaluation: val_f1, test_f1, dev_...")
    tags: dict[str, str] = Field(description="Its other tags: title, threshold, sha256, ...")


class Running(BaseModel):
    version: int | None = Field(description="null: from a folder, not from the registry")
    since: Utc = Field(description="When the detector took it, by the detector's clock")
    took: Took = Field(description="loaded at start, cached at start, or swapped in")


class RegisteredModel(BaseModel):
    name: str
    description: str | None
    updated_at: Utc
    aliases: dict[str, int] = Field(description="champion, challenger, ...: their versions")
    champion: int | None = Field(description="The version the detector should run")
    versions: list[ModelVersion] = Field(description="The newest first")
    running: Running | None = Field(description="What the detector judges with")


class ModelList(BaseModel):
    items: list[RegisteredModel]


class ModelEvent(BaseModel):
    event_id: int
    at: Utc = Field(description="By the clock of who did it: the detector, or logad")
    model: str
    kind: EventKind
    version: int | None
    sha256: str | None = Field(description="The version's manifest")
    previous: int | None = Field(description="swapped, promoted: the version it replaced")
    detail: str | None = Field(
        description="cached, refused, passed, rejected, promoted, dropped: why; shadow: beside"
        " which version"
    )


class ModelEventPage(BaseModel):
    items: list[ModelEvent]
    next: str | None


@router.get("/models", responses={503: {"description": "MLflow could not be asked"}})
def list_models(needs: Needs) -> ModelList:
    try:
        registered = needs.registry.models()
    except RegistryError as exc:
        logger.warning("model registry not reachable", url=needs.registry.url, reason=str(exc))
        raise HTTPException(
            HTTPStatus.SERVICE_UNAVAILABLE, "model registry not reachable"
        ) from None
    newest = (
        select(model_events)
        .where(model_events.c.kind.in_(TOOK))
        .order_by(model_events.c.model, model_events.c.event_id.desc())
        .ext(distinct_on(model_events.c.model))  # each model's newest
    )
    with needs.engine.connect() as connection:
        running = {row["model"]: row for row in connection.execute(newest).mappings()}
    items = []
    for model in registered:
        on: dict[int, list[str]] = {}
        for alias, version in sorted(model.aliases.items()):
            on.setdefault(version, []).append(alias)
        took = running.get(model.name)
        items.append(
            RegisteredModel(
                name=model.name,
                description=model.description,
                updated_at=model.updated_at,
                aliases=model.aliases,
                champion=model.aliases.get(CHAMPION),
                versions=[
                    _version(version, on.get(version.version, [])) for version in model.versions
                ],
                running=None
                if took is None
                else Running(version=took["version"], since=took["at"], took=took["kind"]),
            )
        )
    return ModelList(items=items)


@router.get("/model-events")
def list_model_events(
    needs: Needs,
    model: Annotated[str | None, Query(max_length=32)] = None,
    kind: EventKind | None = None,
    cursor: Cursor = None,
    limit: Limit = DEFAULT_LIMIT,
) -> ModelEventPage:
    """The newest first."""
    query = select(model_events).order_by(model_events.c.event_id.desc()).limit(limit + 1)
    if model is not None:
        query = query.where(model_events.c.model == model)
    if kind is not None:
        query = query.where(model_events.c.kind == kind)
    if cursor is not None:
        (event_id,) = decode(cursor, _AFTER)
        query = query.where(model_events.c.event_id < event_id)
    with needs.engine.connect() as connection:
        rows = connection.execute(query).mappings().all()
    found, after = page(rows, limit, lambda row: (row["event_id"],))
    return ModelEventPage(items=[ModelEvent.model_validate(dict(row)) for row in found], next=after)


def _version(version: Version, aliases: list[str]) -> ModelVersion:
    metrics = {key: value for key, value in version.tags.items() if key.startswith(METRICS)}
    return ModelVersion(
        version=version.version,
        created_at=version.created_at,
        status=version.status,
        description=version.description,
        run_id=version.run_id,
        aliases=aliases,
        metrics=metrics,
        tags={key: value for key, value in version.tags.items() if key not in metrics},
    )
