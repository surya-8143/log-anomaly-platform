"""The models the registry calls champion (task 5.4 (c), ADR 0038).

``logad`` registers each live model (``shop_windows``, ``shop_traces``) in MLflow as one
folder of files per version, tagged with the sha256 of its manifest, and points the
alias ``champion`` at the version to run (``ml/src/logad/shop_registry.py``). Here:

- **Asking:** which version the alias points at, through MLflow's REST API: three calls,
  where the ``mlflow`` package would be most of the image.
- **Fetching:** the version's files go into the cache folder. The manifest must match the
  version's tag, then ``models.py`` checks every other file against the manifest.
- **Remembering:** a note of each version loaded. At start, a model whose version cannot
  be had (registry down) or fails its checks is loaded from the cache at that version.
- **Reloading:** asked again every so often, it loads a version the alias has moved to. A
  version whose files fail their checks is refused (never tried again), and the models
  running stay.
- **Telling:** each of these (loaded, cached, swapped, refused) is also an event
  (model_events.py, ADR 0046) that the runner takes and stores.

The versions that are only on trial, the challengers, are shadow.py's.
"""

from __future__ import annotations

import json
import shutil
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import quote

import httpx

from detector import metrics
from detector.model_events import Kind, ModelEvent, reason, wall_clock
from detector.models import (
    TRACE_MANIFEST,
    WINDOW_MANIFEST,
    Models,
    TraceModel,
    WindowModel,
    sha256,
)
from py_common.logs import get_logger

logger = get_logger()

WINDOWS = "shop_windows"
TRACES = "shop_traces"
CHAMPION = "champion"
CHALLENGER = "challenger"
MANIFESTS = {WINDOWS: WINDOW_MANIFEST, TRACES: TRACE_MANIFEST}
NOTE = "loaded.json"  # in each model's cache folder: the version last loaded
ARTIFACTS = "mlflow-artifacts:/"  # files the tracking server serves itself


class RegistryError(RuntimeError):
    """The registry could not be asked, or gave an answer that cannot be used."""


class VersionError(ValueError):
    """A version's files are not the ones its tags describe."""


@dataclass(frozen=True)
class Version:
    """A registered version: where its files are, and its manifest's sha256 (a tag)."""

    name: str
    number: int
    run_id: str
    path: str  # the folder in its run's files
    sha256: str


class Registry:
    """The calls to MLflow's REST API the detector needs."""

    def __init__(
        self, url: str, *, timeout_s: float = 10.0, transport: httpx.BaseTransport | None = None
    ) -> None:
        self.url = url
        self._http = httpx.Client(base_url=url, timeout=timeout_s, transport=transport)

    def version(self, name: str, alias: str) -> Version:
        """The version `alias` points at; an error if there is none."""
        alias_of = "/api/2.0/mlflow/registered-models/alias"
        return self._version(name, alias, self._json(alias_of, {"name": name, "alias": alias}))

    def find(self, name: str, alias: str) -> Version | None:
        """The version `alias` points at; None if the model has no such alias."""
        body = self._json("/api/2.0/mlflow/registered-models/get", {"name": name})
        try:
            aliases = {one["alias"]: one["version"] for one in body["registered_model"].get(
                "aliases", [])}  # fmt: skip
        except (AttributeError, KeyError, TypeError) as exc:
            raise RegistryError(f"{name}: an answer without {exc}") from exc
        if alias not in aliases:
            return None
        one = {"name": name, "version": str(aliases[alias])}
        return self._version(name, alias, self._json("/api/2.0/mlflow/model-versions/get", one))

    @staticmethod
    def _version(name: str, alias: str, body: dict[str, Any]) -> Version:
        try:
            found = body["model_version"]
            number = int(found["version"])
            run_id = str(found["run_id"])
            source = str(found["source"])
            tags = {tag["key"]: tag["value"] for tag in found.get("tags", [])}
        except (KeyError, TypeError, ValueError) as exc:
            raise RegistryError(f"{name}@{alias}: an answer without {exc}") from exc
        prefix = f"runs:/{run_id}/"
        if not source.startswith(prefix):
            raise RegistryError(f"{name} {number}: its files are at {source}, not in its run")
        if "sha256" not in tags:
            raise RegistryError(f"{name} {number}: no sha256 tag (not registered by logad)")
        path = source.removeprefix(prefix).strip("/")
        return Version(name, number, run_id, path, tags["sha256"])

    def download(self, version: Version, folder: Path) -> None:
        """Every file of the version's folder into `folder`."""
        files_of = "/api/2.0/mlflow/artifacts/list"
        listing = self._json(files_of, {"run_id": version.run_id, "path": version.path})
        root = str(listing.get("root_uri", ""))
        if not root.startswith(ARTIFACTS):
            raise RegistryError(
                f"{version.name} {version.number}: its files are at {root}, not served by the"
                " tracking server (mlflow server --serve-artifacts)"
            )
        files = [entry for entry in listing.get("files", []) if not entry.get("is_dir")]
        if not files:
            raise RegistryError(f"{version.name} {version.number}: no files")
        # Every name is checked before any file is written: only plain files of the
        # version's own folder, never a path that climbs out of `folder`.
        relatives = [PurePosixPath(str(entry.get("path", ""))) for entry in files]
        for relative in relatives:
            if relative.parent != PurePosixPath(version.path) or relative.name in ("", "..", "."):
                raise RegistryError(f"{version.name} {version.number}: unexpected file {relative}")
        base = root.removeprefix(ARTIFACTS).strip("/")
        for relative in relatives:
            response = self._get(
                f"/api/2.0/mlflow-artifacts/artifacts/{quote(f'{base}/{relative}')}"
            )
            (folder / relative.name).write_bytes(response.content)

    def close(self) -> None:
        self._http.close()

    def _json(self, endpoint: str, params: dict[str, str]) -> dict[str, Any]:
        try:
            body = self._get(endpoint, params).json()
        except ValueError as exc:
            raise RegistryError(f"{endpoint}: not JSON") from exc
        if not isinstance(body, dict):
            raise RegistryError(f"{endpoint}: not a JSON object")
        return body

    def _get(self, path: str, params: dict[str, str] | None = None) -> httpx.Response:
        try:
            response = self._http.get(path, params=params)
        except httpx.HTTPError as exc:
            raise RegistryError(f"{self.url}: {exc!r}") from exc
        if response.status_code != httpx.codes.OK:
            raise RegistryError(f"{path}: HTTP {response.status_code}: {response.text[:200]}")
        return response


class Copies:
    """Versions' files on this machine: `home`/<model>/<number>."""

    def __init__(self, registry: Registry, home: Path) -> None:
        self._registry = registry
        self._home = home

    def fetch(self, version: Version) -> Path:
        """The version's folder: downloaded unless a copy is already there. Files go to a
        new folder first, which takes the version's name once its manifest matches the tag,
        so a download cut short never looks complete."""
        folder = self.folder(version)
        home = folder.parent
        if self.matches(version):
            return folder
        home.mkdir(parents=True, exist_ok=True)
        part = Path(tempfile.mkdtemp(prefix=f".{version.number}-", dir=home))
        try:
            self._registry.download(version, part)
            if not _is(part, version):
                raise VersionError(
                    f"{version.name} {version.number}: {MANIFESTS[version.name]} does not match"
                    " the version's sha256 tag"
                )
            shutil.rmtree(folder, ignore_errors=True)
            part.rename(folder)
        finally:
            shutil.rmtree(part, ignore_errors=True)
        return folder

    def folder(self, version: Version) -> Path:
        return self._home / version.name / str(version.number)

    def matches(self, version: Version) -> bool:
        """Whether its copy is there, and is what its tag says."""
        return _is(self.folder(version), version)

    def keep_only(self, version: Version) -> None:
        """Drops the other versions' copies."""
        for child in (self._home / version.name).iterdir():
            if child.is_dir() and child.name != str(version.number):
                shutil.rmtree(child, ignore_errors=True)


def _is(folder: Path, version: Version) -> bool:
    manifest = folder / MANIFESTS[version.name]
    return manifest.is_file() and sha256(manifest) == version.sha256


class Champions:
    """Both models at the versions `alias` points at, fetched into `cache`."""

    def __init__(
        self,
        registry: Registry,
        cache: Path,
        alias: str = CHAMPION,
        clock: Callable[[], datetime] = wall_clock,
    ) -> None:
        self.registry = registry
        self.alias = alias
        self._cache = cache
        self._copies = Copies(registry, cache)
        self._clock = clock
        self._refused: set[tuple[str, int]] = set()
        self._events: list[ModelEvent] = []

    def take_events(self) -> list[ModelEvent]:
        """What happened to the models since the last call, oldest first: the runner
        stores it (model_events.py)."""
        events, self._events = self._events, []
        return events

    def load(self) -> Models:
        """At start: both models at the versions the alias points at. A model whose
        version cannot be had (registry unreachable) or fails its checks comes from the
        cache, at the version loaded last; with none there, the error is raised."""
        trace_version, traces = self._start(TRACES, TraceModel.load)
        window_version, windows = self._start(WINDOWS, WindowModel.load)
        models = Models(
            traces,
            windows,
            trace_version=trace_version.number,
            window_version=window_version.number,
        )
        self._remember(trace_version)
        self._remember(window_version)
        return models

    def _start[M](self, name: str, load: Callable[[Path], M]) -> tuple[Version, M]:
        version = None
        try:
            version = self.registry.version(name, self.alias)
            model = load(self._copies.fetch(version))
        except Exception as exc:  # whatever went wrong, the cache may still have a model
            last = self._remembered(name)
            if (
                last is None
                or (version is not None and version.number == last.number)
                or not self._copies.matches(last)
            ):
                raise
            if version is not None and not isinstance(exc, RegistryError):
                self._refuse(version, exc)
            logger.warning("model from the cache: the version loaded last", model=name,
                           version=last.number, err=str(exc))  # fmt: skip
            model = load(self._copies.folder(last))
            self._event(last, "cached", detail=reason(exc))
            return last, model
        self._event(version, "loaded")
        return version, model

    def check(self, running: Models) -> Models | None:
        """The models to run from now on if the alias has moved, else None. A registry
        that cannot be asked, or a version that fails its checks, is logged and counted,
        and the running models stay."""
        try:
            versions = [
                self.registry.version(TRACES, self.alias),
                self.registry.version(WINDOWS, self.alias),
            ]
        except RegistryError as exc:
            metrics.REGISTRY_ERRORS.inc()
            logger.warning("registry unreachable: the running models stay", err=str(exc))
            return None
        models = running
        for version in versions:
            loaded = running.trace_version if version.name == TRACES else running.window_version
            if version.number == loaded or (version.name, version.number) in self._refused:
                continue
            try:
                models = self._swap_in(models, version)
            except RegistryError as exc:  # asked again at the next check
                metrics.REGISTRY_ERRORS.inc()
                logger.warning("model version not fetched", model=version.name,
                               version=version.number, err=str(exc))  # fmt: skip
            except Exception as exc:  # a bad version must not stop detection
                self._refuse(version, exc)
        return None if models is running else models

    def _refuse(self, version: Version, exc: Exception) -> None:
        """Never tried again: its files are what the registry has for it."""
        self._refused.add((version.name, version.number))
        metrics.VERSIONS_REFUSED.labels(model=version.name).inc()
        logger.error("model version refused", model=version.name, version=version.number,
                     err=str(exc))  # fmt: skip
        self._event(version, "refused", detail=reason(exc))

    def _swap_in(self, models: Models, version: Version) -> Models:
        folder = self._copies.fetch(version)
        if version.name == TRACES:
            previous = models.trace_version
            models = replace(models, traces=TraceModel.load(folder), trace_version=version.number)
        else:
            previous = models.window_version
            models = replace(models, windows=WindowModel.load(folder),
                             window_version=version.number)  # fmt: skip
        self._remember(version)
        self._event(version, "swapped", previous=previous)
        return models

    def _event(
        self, version: Version, kind: Kind, previous: int | None = None, detail: str | None = None
    ) -> None:
        self._events.append(
            ModelEvent(
                at=self._clock(),
                model=version.name,
                kind=kind,
                version=version.number,
                sha256=version.sha256,
                previous=previous,
                detail=detail,
            )
        )

    def _remember(self, version: Version) -> None:
        """Notes the version as the one loaded, and drops the other versions' copies."""
        note = {"version": version.number, "sha256": version.sha256}
        (self._cache / version.name / NOTE).write_text(json.dumps(note), encoding="utf-8")
        self._copies.keep_only(version)

    def _remembered(self, name: str) -> Version | None:
        try:
            note = json.loads((self._cache / name / NOTE).read_text(encoding="utf-8"))
            return Version(name, int(note["version"]), "", "", str(note["sha256"]))
        except (OSError, ValueError, KeyError, TypeError):
            return None
