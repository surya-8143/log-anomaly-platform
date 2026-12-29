"""The shop's two live models, loaded from their folders (task 5.3, ADR 0033 and 0034).

- **The trace model** (``traces.json``): the known patterns of normal requests. A trace's
  pattern is its keys, sorted; a trace alerts when its pattern is not one of them.
- **The window model** (``windows.json`` and one ONNX file per service): PCA residual per
  service. A window alerts when its score is at or above its service's threshold.

Loading checks every file against what the manifest says (its sha256, and the features
and service an ONNX file carries in its own metadata), so a wrong or mismatched file
fails at load time rather than scoring silently.

Since ADR 0103 a window model also says what was normal in its training (`Normal`), for
drift.py to compare with. An older version does not, and runs without it.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

import numpy as np
import numpy.typing as npt
import onnxruntime as ort

from detector.windows import Row, expected_features, keys_of

TRACE_MANIFEST = "traces.json"
WINDOW_MANIFEST = "windows.json"
TRACE_MODEL = "lookup"
WINDOW_MODEL = "pca"
WINDOW_INPUT = "counts"
WINDOW_OUTPUT = "score"


class ModelError(ValueError):
    """A model folder is incomplete, or its files do not match their manifest."""


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        while block := file.read(1 << 20):
            digest.update(block)
    return digest.hexdigest()


def _manifest(folder: Path, name: str) -> dict[str, Any]:
    path = folder / name
    if not path.is_file():
        raise ModelError(f"{path}: missing")
    manifest: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return manifest


# ---------------------------------------------------------------- the trace model


@dataclass(frozen=True)
class TraceVerdict:
    alert: bool
    pattern: tuple[str, ...]
    new_keys: tuple[str, ...]  # keys no normal training trace wrote, in pattern order


@dataclass(frozen=True)
class TraceModel:
    """The known patterns: each normal training trace's keys, sorted."""

    patterns: frozenset[tuple[str, ...]]
    keys: frozenset[str]
    manifest: Mapping[str, Any]

    @classmethod
    def from_manifest(cls, manifest: Mapping[str, Any]) -> TraceModel:
        if manifest.get("model") != TRACE_MODEL:
            raise ModelError(f"traces.json: model {manifest.get('model')!r}, not {TRACE_MODEL!r}")
        patterns = frozenset(tuple(p["keys"]) for p in manifest["patterns"])
        if any(list(p) != sorted(p) for p in patterns):
            raise ModelError("traces.json: a pattern's keys are not sorted")
        keys = frozenset(k for p in patterns for k in p)
        if keys != frozenset(manifest["keys"]):
            raise ModelError("traces.json: its keys are not the keys of its patterns")
        return cls(patterns, keys, manifest)

    @classmethod
    def load(cls, folder: Path) -> TraceModel:
        return cls.from_manifest(_manifest(folder, TRACE_MANIFEST))

    def check(self, keys: Sequence[str]) -> TraceVerdict:
        """The verdict on a trace whose lines had `keys` (in any order)."""
        pattern = tuple(sorted(keys))
        new = tuple(k for k in dict.fromkeys(pattern) if k not in self.keys)
        return TraceVerdict(pattern not in self.patterns, pattern, new)


# ---------------------------------------------------------------- the window model


@dataclass(frozen=True)
class Normal:
    """What was normal for a service when its model was trained (ADR 0103)."""

    lines: Mapping[str, int]  # the training minutes' lines, by key
    # The held-out normal minutes, by their scores: part i holds those from
    # score_edges[i - 1] to below score_edges[i], score_minutes[i] of them.
    score_edges: tuple[float, ...]
    score_minutes: tuple[int, ...]


def _normal(service: str, keys: Sequence[str], entry: Mapping[str, Any] | None) -> Normal | None:
    if entry is None:
        return None
    normal = Normal(
        {key: int(lines) for key, lines in entry["lines"].items()},
        tuple(float(edge) for edge in entry["scores"]["edges"]),
        tuple(int(minutes) for minutes in entry["scores"]["minutes"]),
    )
    edges, minutes = normal.score_edges, normal.score_minutes
    if set(normal.lines) != set(keys) or min(normal.lines.values(), default=1) < 1:
        raise ModelError(f"{service}: its normal lines are not those of its keys")
    if list(edges) != sorted(edges) or len(minutes) != len(edges) + 1:
        raise ModelError(f"{service}: its normal scores do not add up")
    if min(minutes) < 0 or sum(minutes) == 0:
        raise ModelError(f"{service}: its normal scores do not add up")
    return normal


@dataclass(frozen=True)
class ServiceModel:
    """One service's PCA residual model, as ONNX Runtime runs it."""

    service: str
    features: tuple[str, ...]
    keys: tuple[str, ...]
    threshold: float
    session: ort.InferenceSession
    normal: Normal | None = None  # None: a version from before ADR 0103

    def scores(self, rows: Sequence[Row] | npt.NDArray[np.float64]) -> npt.NDArray[np.float64]:
        x = np.asarray(rows, dtype=np.float64).reshape(-1, len(self.features))
        (out,) = self.session.run([WINDOW_OUTPUT], {WINDOW_INPUT: x})
        return np.asarray(out, dtype=np.float64).reshape(-1)


def _session(path: Path) -> ort.InferenceSession:
    options = ort.SessionOptions()
    options.intra_op_num_threads = 1  # one small matrix a minute per service
    options.inter_op_num_threads = 1
    return ort.InferenceSession(str(path), options, providers=["CPUExecutionProvider"])


def _service_model(
    folder: Path, service: str, entry: Mapping[str, Any], window_s: int
) -> ServiceModel:
    path = folder / entry["file"]
    if not path.is_file():
        raise ModelError(f"{path}: missing")
    if sha256(path) != entry["sha256"]:
        raise ModelError(f"{path}: its sha256 is not the one windows.json gives")
    features = tuple(entry["features"])
    keys = tuple(keys_of(features))
    if list(features) != expected_features(keys):
        raise ModelError(f"{service}: its features are not in the order the detector builds")
    session = _session(path)
    meta = session.get_modelmeta().custom_metadata_map
    if meta.get("logad.service") != service:
        raise ModelError(f"{path}: made for {meta.get('logad.service')!r}, not {service!r}")
    if json.loads(meta.get("logad.features", "null")) != list(features):
        raise ModelError(f"{path}: its features differ from windows.json's")
    if meta.get("logad.window_s") != str(window_s):
        raise ModelError(f"{path}: made for {meta.get('logad.window_s')} s windows")
    normal = _normal(service, keys, entry.get("normal"))
    return ServiceModel(service, features, keys, float(entry["threshold"]), session, normal)


@dataclass(frozen=True)
class WindowModel:
    """Every service's model, and the window length they were trained on."""

    window: timedelta
    services: Mapping[str, ServiceModel]
    manifest: Mapping[str, Any]

    @classmethod
    def load(cls, folder: Path) -> WindowModel:
        manifest = _manifest(folder, WINDOW_MANIFEST)
        if manifest.get("model") != WINDOW_MODEL:
            raise ModelError(f"windows.json: model {manifest.get('model')!r}, not {WINDOW_MODEL!r}")
        window_s = int(manifest["window_s"])
        services = {
            service: _service_model(folder, service, entry, window_s)
            for service, entry in sorted(manifest["services"].items())
        }
        if not services:
            raise ModelError("windows.json: no services")
        return cls(timedelta(seconds=window_s), services, manifest)


# ---------------------------------------------------------------- both


@dataclass(frozen=True)
class Models:
    """The models the detector runs, and which registered versions they are (None when
    loaded from a folder rather than the registry)."""

    traces: TraceModel
    windows: WindowModel
    trace_version: int | None = None
    window_version: int | None = None

    @classmethod
    def load(
        cls,
        traces_dir: Path,
        windows_dir: Path,
        *,
        trace_version: int | None = None,
        window_version: int | None = None,
    ) -> Models:
        return cls(
            TraceModel.load(traces_dir),
            WindowModel.load(windows_dir),
            trace_version,
            window_version,
        )
