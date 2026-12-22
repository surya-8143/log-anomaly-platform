"""The model registry, MLflow, as the API reads it (ADR 0053).

Two calls of MLflow's REST API give everything the Models page shows: the registered
models, with their aliases (`champion`, `challenger`), and every version, with its tags.
logad writes what a version is and how well it did as those tags: its title, threshold,
validation and test scores, faults caught on the dev days. Its runs hold no metrics.

The API never writes to the registry: logad registers versions and moves aliases.
The `mlflow` package is not needed for two GETs, and would be most of the image.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import httpx

PAGE = 1_000  # MLflow's most rows per answer
MAX_PAGES = 20  # a registry larger than 20,000 rows is not this one


class RegistryError(RuntimeError):
    """The registry could not be asked, or gave an answer that cannot be read."""


@dataclass(frozen=True)
class Version:
    model: str
    version: int
    created_at: datetime
    status: str  # READY, PENDING_REGISTRATION or FAILED_REGISTRATION
    description: str | None
    run_id: str | None
    tags: dict[str, str]


@dataclass(frozen=True)
class Model:
    name: str
    description: str | None
    updated_at: datetime
    aliases: dict[str, int]  # champion -> 3
    versions: list[Version] = field(default_factory=list)  # newest first


class Registry:
    """Reads the registered models from MLflow's tracking server at `url`."""

    def __init__(
        self, url: str, *, timeout_s: float = 5.0, transport: httpx.BaseTransport | None = None
    ) -> None:
        self.url = url
        self._http = httpx.Client(base_url=url, timeout=timeout_s, transport=transport)

    def models(self) -> list[Model]:
        """Every registered model by name, with its versions."""
        try:
            versions: dict[str, list[Version]] = {}
            for found in self._search("model-versions", "model_versions"):
                version = _version(found)
                versions.setdefault(version.model, []).append(version)
            models = [
                Model(
                    name=str(found["name"]),
                    description=found.get("description") or None,
                    updated_at=_time(found["last_updated_timestamp"]),
                    aliases={
                        str(alias["alias"]): int(alias["version"])
                        for alias in found.get("aliases", [])
                    },
                    versions=sorted(
                        versions.get(str(found["name"]), []),
                        key=lambda version: version.version,
                        reverse=True,
                    ),
                )
                for found in self._search("registered-models", "registered_models")
            ]
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            raise RegistryError(f"an answer that cannot be read: {exc!r}") from exc
        return sorted(models, key=lambda model: model.name)

    def close(self) -> None:
        self._http.close()

    def _search(self, what: str, key: str) -> Iterator[dict[str, Any]]:
        params: dict[str, str | int] = {"max_results": PAGE}
        for _ in range(MAX_PAGES):
            body = self._json(f"/api/2.0/mlflow/{what}/search", params)
            yield from body.get(key, [])
            token = body.get("next_page_token")
            if not token:
                return
            params = {"max_results": PAGE, "page_token": str(token)}
        raise RegistryError(f"{what}: more than {MAX_PAGES} pages")

    def _json(self, endpoint: str, params: dict[str, str | int]) -> dict[str, Any]:
        try:
            response = self._http.get(endpoint, params=params)
            response.raise_for_status()
            body = response.json()
        except httpx.HTTPError as exc:
            raise RegistryError(f"{endpoint}: {exc}") from exc
        except ValueError as exc:
            raise RegistryError(f"{endpoint}: not JSON") from exc
        if not isinstance(body, dict):
            raise RegistryError(f"{endpoint}: not a JSON object")
        return body


def _version(found: dict[str, Any]) -> Version:
    return Version(
        model=str(found["name"]),
        version=int(found["version"]),
        created_at=_time(found["creation_timestamp"]),
        status=str(found.get("status", "READY")),
        description=found.get("description") or None,
        run_id=found.get("run_id") or None,
        tags={str(tag["key"]): str(tag["value"]) for tag in found.get("tags", [])},
    )


def _time(milliseconds: object) -> datetime:
    """MLflow's times: milliseconds since 1970, as a number or a string."""
    return datetime.fromtimestamp(int(str(milliseconds)) / 1_000, UTC)
