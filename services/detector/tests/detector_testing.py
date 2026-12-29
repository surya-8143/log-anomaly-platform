"""Helpers for the detector's tests: lines, small models, a made-up shop, and the
detector itself running in a thread.

`shop_rows` makes lines the way the demo shop writes them (page views, checkouts,
declines, health checks), as rows with the columns ``logad export`` reads from
platform-db. `train` turns a baseline of them into real model folders with ``logad``'s
own training code, and the parity tests give the same rows to ``logad`` and to the
detector. `event_json` turns a line into a logs.parsed message, and `RunningDetector`
runs the whole service (runner.serve) on them. `FakeMlflow` answers the registry calls
of champion.py.
"""

from __future__ import annotations

import json
import shutil
import threading
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import TracebackType
from typing import Any, Self, cast

import httpx
import numpy as np
import onnxruntime as ort
import polars as pl

from detector.champion import ARTIFACTS, CHAMPION, MANIFESTS, Registry
from detector.config import Settings
from detector.detect import TraceAnomaly, WindowScore
from detector.lines import Line, line_from
from detector.models import (
    WINDOW_MANIFEST,
    Models,
    ServiceModel,
    TraceModel,
    WindowModel,
    sha256,
)
from detector.runner import serve
from detector.windows import expected_features
from logad import shop_traces as st
from logad import shop_windows as sw
from logad.shop import READ_COLUMNS, Dataset, Period, build_dataset, faults_frame

T0 = datetime(2026, 12, 21, 10, 0, tzinfo=UTC)
MINUTE = timedelta(minutes=1)
SF, ORDERS, PAYMENTS = "shop-storefront", "shop-orders", "shop-payments"
SERVICES = (ORDERS, PAYMENTS, SF)
DONE = "request completed"

_ids = iter(range(1, 1 << 60))
#: Each template text's ID in the made-up rows (as log_templates numbers them).
TEMPLATE_IDS: dict[str, int] = {}


def next_id() -> str:
    return f"{next(_ids):032x}"


def line(
    service: str = SF,
    template: str = DONE,
    *,
    at: datetime = T0,
    severity: str | None = "info",
    method: str | None = None,
    route: str | None = None,
    status: int | None = None,
    duration_ms: float | None = None,
    trace_id: str | None = None,
    event_id: str | None = None,
) -> Line:
    return Line(
        event_id=event_id or next_id(),
        time=at,
        service=service,
        severity=severity,
        template=template,
        method=method,
        route=route,
        status_code=status,
        duration_ms=duration_ms,
        trace_id=trace_id,
    )


def request(
    service: str, method: str, route: str, status: int, *, at: datetime, **kwargs: Any
) -> Line:
    severity = "error" if status >= 500 else "info"
    return line(
        service, DONE, at=at, method=method, route=route, status=status, severity=severity, **kwargs
    )


# ---------------------------------------------------------------- logs.parsed messages


def event_json(added: Line) -> bytes:
    """A line as the logs.parsed message log-ingestor writes for it (its contract is
    contracts/logs.parsed.schema.json): numbers in attributes are floats (ADR 0024)."""
    attributes: dict[str, Any] = {}
    if added.method is not None:
        attributes["method"] = added.method
    if added.route is not None:
        attributes["route"] = added.route
    if added.status_code is not None:
        attributes["status_code"] = float(added.status_code)
    if added.duration_ms is not None:
        attributes["duration_ms"] = float(added.duration_ms)
    message = {
        "event_id": added.event_id,
        "time": added.time.isoformat(),
        "service": added.service,
        "severity": added.severity,
        "message": added.template,
        "template_id": TEMPLATE_IDS.setdefault(added.template, len(TEMPLATE_IDS) + 1),
        "template": added.template,
        "attributes": attributes,
        "trace_id": added.trace_id,
        "span_id": None,
        "stream": "stdout",
    }
    return json.dumps(message).encode()


class RunningDetector:
    """The detector (runner.serve) in a thread for the length of a `with` block, then
    stopped as SIGTERM would stop it. An error that stopped it is kept in `error`."""

    def __init__(self, settings: Settings) -> None:
        self.error: Exception | None = None
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._serve, args=(settings,), daemon=True)

    def _serve(self, settings: Settings) -> None:
        try:
            serve(settings, self._stop)
        except Exception as exc:
            self.error = exc

    @property
    def running(self) -> bool:
        return self._thread.is_alive()

    def __enter__(self) -> Self:
        self._thread.start()
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self._stop.set()
        self._thread.join(timeout=30)
        assert not self._thread.is_alive(), "the detector did not stop within 30 s"


# ---------------------------------------------------------------- findings

SEEN = T0 + 2 * MINUTE + timedelta(seconds=16, microseconds=250)  # the detector's clock
DB_ERROR = f"{ORDERS} | error | database error"
FAILED = f"{ORDERS} | error | request completed | POST /orders 503"


def window_score(**changes: Any) -> WindowScore:
    values: dict[str, Any] = {
        "service": ORDERS,
        "start": T0 + MINUTE,
        "end": T0 + 2 * MINUTE,
        "score": 12.5,
        "threshold": 2.5,
        "lines": 40,
        "errors": 6,
        "unseen": ((DB_ERROR, 3), (FAILED, 3)),
        "model_version": 2,
    }
    return WindowScore(**{**values, **changes})


def trace_anomaly(**changes: Any) -> TraceAnomaly:
    values: dict[str, Any] = {
        "trace_id": "ab" * 16,
        "start": T0 + timedelta(seconds=70),
        "end": T0 + timedelta(seconds=70) + timedelta(milliseconds=13),
        "services": (SF, ORDERS),
        "keys": (f"{SF} | info | checkout started", DB_ERROR, DB_ERROR, FAILED),
        "new_keys": (DB_ERROR, FAILED),
        "errors": 3,
        "model_version": 1,
    }
    return TraceAnomaly(**{**values, **changes})


# ---------------------------------------------------------------- small models


@dataclass
class SumSession:
    """Stands in for an ONNX session: a row's score is the sum of its features."""

    service: str

    def run(self, outputs: Sequence[str], feeds: Mapping[str, Any]) -> list[Any]:
        return [np.asarray(feeds["counts"], dtype=np.float64).sum(axis=1)]


def window_model(
    keys: Mapping[str, Sequence[str]], threshold: float = 1e9, window_s: int = 60
) -> WindowModel:
    services = {
        service: ServiceModel(
            service=service,
            features=tuple(expected_features(list(k))),
            keys=tuple(k),
            threshold=threshold,
            session=cast(ort.InferenceSession, SumSession(service)),
        )
        for service, k in sorted(keys.items())
    }
    return WindowModel(timedelta(seconds=window_s), services, {"window_s": window_s})


def trace_model(patterns: Sequence[Sequence[str]]) -> TraceModel:
    sorted_patterns = [sorted(p) for p in patterns]
    return TraceModel.from_manifest(
        {
            "model": "lookup",
            "keys": sorted({k for p in sorted_patterns for k in p}),
            "patterns": [{"keys": p, "count": 1} for p in sorted_patterns],
        }
    )


def models(
    patterns: Sequence[Sequence[str]] = (),
    keys: Mapping[str, Sequence[str]] | None = None,
    threshold: float = 1e9,
    window_s: int = 60,
) -> Models:
    return Models(
        trace_model(patterns),
        window_model(keys or {s: [] for s in SERVICES}, threshold, window_s),
        trace_version=1,
        window_version=2,
    )


# ---------------------------------------------------------------- a made-up shop


def _hex(rng: np.random.Generator) -> str:
    return "".join(f"{b:02x}" for b in rng.integers(0, 256, 16))


def shop_rows(
    start: datetime,
    minutes: int,
    *,
    seed: int = 0,
    broken: Sequence[int] = (),
    silent_payments: Sequence[int] = (),
    nothing: Sequence[int] = (),
    slow: Sequence[int] = (),
    new_route: Sequence[int] = (),
) -> list[dict[str, Any]]:
    """Lines of `minutes` minutes of shop traffic from `start`, as rows with the columns
    of ``logad.shop.READ_COLUMNS``. In the listed minutes: checkouts fail on the database
    (`broken`), shop-payments writes nothing (`silent_payments`), nobody writes anything
    (`nothing`), requests are 10 times slower (`slow`), or a page asks for a route never
    asked for before (`new_route`)."""
    rng = np.random.default_rng(seed)
    rows: list[dict[str, Any]] = []

    def add(
        at: datetime,
        service: str,
        template: str,
        trace_id: str | None,
        *,
        severity: str = "info",
        method: str | None = None,
        route: str | None = None,
        status: int | None = None,
        duration: float | None = None,
    ) -> None:
        rows.append(
            {
                "time": at,
                "event_id": next_id(),
                "service": service,
                "severity": severity,
                "template_id": TEMPLATE_IDS.setdefault(template, len(TEMPLATE_IDS) + 1),
                "template": template,
                "method": method,
                "route": route,
                "status_code": status,
                "duration_ms": duration,
                "trace_id": trace_id,
            }
        )

    for m in range(minutes):
        if m in nothing:
            continue
        base = start + m * MINUTE
        scale = 10.0 if m in slow else 1.0

        def ms(lo: float, hi: float, scale: float = scale) -> float:
            return round(float(rng.uniform(lo, hi)) * scale, 3)

        services = [s for s in SERVICES if not (m in silent_payments and s == PAYMENTS)]
        for second in range(5, 60, 10):  # Docker's health checks
            for service in services:
                at = base + timedelta(seconds=second, milliseconds=int(rng.integers(0, 900)))
                add(
                    at,
                    service,
                    DONE,
                    _hex(rng),
                    method="GET",
                    route="/healthz",
                    status=200,
                    duration=ms(0.2, 1.5),
                )
        for _ in range(int(rng.integers(4, 12))):  # page views
            at = base + timedelta(milliseconds=int(rng.integers(0, 59_000)))
            add(
                at,
                SF,
                DONE,
                _hex(rng),
                method="GET",
                route="/products",
                status=200,
                duration=ms(2, 30),
            )
        if m in new_route:
            at = base + timedelta(seconds=30)
            add(
                at,
                SF,
                DONE,
                _hex(rng),
                method="GET",
                route="/coupons",
                status=404,
                duration=ms(1, 3),
            )
        for _ in range(int(rng.integers(1, 4))):  # checkouts
            trace = _hex(rng)
            at = base + timedelta(milliseconds=int(rng.integers(0, 58_000)))
            add(at, SF, "checkout started", trace)
            add(at + timedelta(milliseconds=3), ORDERS, "order created", trace)
            if m in broken:
                add(
                    at + timedelta(milliseconds=9),
                    ORDERS,
                    "database error",
                    trace,
                    severity="error",
                )
                add(
                    at + timedelta(milliseconds=10),
                    ORDERS,
                    DONE,
                    trace,
                    severity="error",
                    method="POST",
                    route="/orders",
                    status=503,
                    duration=ms(5, 9),
                )
                add(at + timedelta(milliseconds=12), SF, "checkout failed", trace, severity="error")
                add(
                    at + timedelta(milliseconds=13),
                    SF,
                    DONE,
                    trace,
                    severity="error",
                    method="POST",
                    route="/checkout",
                    status=502,
                    duration=ms(10, 15),
                )
                continue
            if m in silent_payments:
                add(
                    at + timedelta(milliseconds=500),
                    ORDERS,
                    "payment failed",
                    trace,
                    severity="error",
                )
                add(
                    at + timedelta(milliseconds=501),
                    ORDERS,
                    DONE,
                    trace,
                    severity="error",
                    method="POST",
                    route="/orders",
                    status=503,
                    duration=ms(500, 510),
                )
                add(
                    at + timedelta(milliseconds=503),
                    SF,
                    DONE,
                    trace,
                    severity="error",
                    method="POST",
                    route="/checkout",
                    status=502,
                    duration=ms(505, 515),
                )
                continue
            declined = bool(rng.random() < 0.15)
            pay = at + timedelta(milliseconds=6)
            if declined:
                add(pay, PAYMENTS, "payment declined", trace, severity="warn")
                add(
                    pay + timedelta(milliseconds=1),
                    PAYMENTS,
                    DONE,
                    trace,
                    method="POST",
                    route="/payments/authorize",
                    status=402,
                    duration=ms(1, 4),
                )
                add(
                    pay + timedelta(milliseconds=3),
                    ORDERS,
                    "payment declined",
                    trace,
                    severity="warn",
                )
                add(
                    pay + timedelta(milliseconds=4),
                    ORDERS,
                    DONE,
                    trace,
                    method="POST",
                    route="/orders",
                    status=402,
                    duration=ms(8, 20),
                )
                add(
                    pay + timedelta(milliseconds=6),
                    SF,
                    DONE,
                    trace,
                    method="POST",
                    route="/checkout",
                    status=402,
                    duration=ms(12, 30),
                )
                continue
            add(pay, PAYMENTS, "payment authorized", trace)
            add(
                pay + timedelta(milliseconds=1),
                PAYMENTS,
                DONE,
                trace,
                method="POST",
                route="/payments/authorize",
                status=201,
                duration=ms(1, 4),
            )
            add(pay + timedelta(milliseconds=3), ORDERS, "order paid", trace)
            add(
                pay + timedelta(milliseconds=4),
                ORDERS,
                DONE,
                trace,
                method="POST",
                route="/orders",
                status=201,
                duration=ms(8, 20),
            )
            add(
                pay + timedelta(milliseconds=6),
                SF,
                DONE,
                trace,
                method="POST",
                route="/checkout",
                status=201,
                duration=ms(12, 30),
            )
    rows.sort(key=lambda r: (r["time"], r["service"], r["event_id"]))
    return rows


def attributes_of(row: Mapping[str, Any]) -> dict[str, Any]:
    """A row's attributes as a logs.parsed message carries them: JSON numbers arrive
    as floats (the Collector's OTLP conversion, ADR 0024)."""
    attributes: dict[str, Any] = {}
    for name in ("method", "route"):
        if row[name] is not None:
            attributes[name] = row[name]
    if row["status_code"] is not None:
        attributes["status_code"] = float(row["status_code"])
    if row["duration_ms"] is not None:
        attributes["duration_ms"] = float(row["duration_ms"])
    return attributes


def lines_of(rows: Sequence[Mapping[str, Any]]) -> list[Line]:
    return [
        line_from(
            event_id=r["event_id"],
            time=r["time"],
            service=r["service"],
            severity=r["severity"],
            template=r["template"],
            attributes=attributes_of(r),
            trace_id=r["trace_id"],
        )
        for r in rows
    ]


# ---------------------------------------------------------------- real models, trained by logad

BASELINE_START = T0 - timedelta(days=1)
BASELINE_MINUTES = 120
#: Tiny LogBERT-lite settings: it is trained for comparison only, and fast here.
TINY_LOGBERT = {
    "d_model": 16,
    "heads": 2,
    "layers": 1,
    "ff_dim": 32,
    "max_len": 16,
    "epochs": 1,
    "samples_per_epoch": 256,
    "batch_size": 64,
}


def export(rows: Sequence[Mapping[str, Any]], start: datetime, minutes: int) -> Dataset:
    """What ``logad export`` makes of the rows of `minutes` minutes from `start`."""
    lines = pl.DataFrame(list(rows), schema=READ_COLUMNS, orient="row")
    period = Period.aligned(start, start + minutes * MINUTE, 60)
    return build_dataset(lines, faults_frame([], period.until, 0), period)


def write_export(folder: Path, dataset: Dataset) -> Path:
    folder.mkdir(parents=True)
    for name in ("events", "traces", "windows"):
        getattr(dataset, name).write_parquet(folder / f"{name}.parquet")
    summary = {"window_s": 60, "faults": []}
    (folder / "summary.json").write_text(json.dumps(summary), encoding="utf-8")
    return folder


@dataclass(frozen=True)
class Trained:
    baseline: Path  # the export the models were trained on
    windows: Path  # windows.json and one ONNX file per service
    traces: Path  # traces.json


def train(root: Path) -> Trained:
    """Both shop models, trained by ``logad`` on two hours of normal made-up traffic."""
    rows = shop_rows(BASELINE_START, BASELINE_MINUTES, seed=0)
    baseline = write_export(root / "baseline", export(rows, BASELINE_START, BASELINE_MINUTES))
    windows, traces = root / "shop_windows", root / "shop_traces"
    reports = root / "reports"
    sw.train_shop_windows(baseline, windows, reports / "windows.json", sw.WindowSettings())
    settings = st.TraceSettings(logbert=TINY_LOGBERT)
    st.train_shop_traces(baseline, traces, reports / "traces.json", settings)
    return Trained(baseline, windows, traces)


# ---------------------------------------------------------------- the registry


def retuned(windows: Path, dest: Path, factor: float = 2.0) -> Path:
    """A copy of a window model folder with every threshold times `factor`: a new
    windows.json, so a new version when registered."""
    shutil.copytree(windows, dest)
    path = dest / WINDOW_MANIFEST
    manifest = json.loads(path.read_text(encoding="utf-8"))
    for entry in manifest["services"].values():
        entry["threshold"] *= factor
    path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return dest


ALIAS_OF = "/api/2.0/mlflow/registered-models/alias"
MODEL = "/api/2.0/mlflow/registered-models/get"
VERSION = "/api/2.0/mlflow/model-versions/get"
FILES_OF = "/api/2.0/mlflow/artifacts/list"
FILE = "/api/2.0/mlflow-artifacts/artifacts/"


@dataclass(frozen=True)
class FakeVersion:
    folder: Path  # its files
    run_id: str
    source: str
    tags: Mapping[str, str]


class FakeMlflow:
    """MLflow's tracking server as far as champion.py asks it, answering as MLflow 3.18
    does: the version an alias points at, a run's files, and a file."""

    URL = "http://mlflow.test"

    def __init__(self) -> None:
        self.versions: dict[str, list[FakeVersion]] = {}
        self.aliases: dict[tuple[str, str], int] = {}  # (model, alias): version
        self.asked: list[str] = []  # the paths asked for, in order
        self.down = False  # every call: connection refused
        self.broken: set[str] = set()  # file names answered with HTTP 500
        self.listing: Callable[[dict[str, Any]], dict[str, Any]] = lambda answer: answer

    def register(
        self,
        name: str,
        folder: Path,
        *,
        alias: str = CHAMPION,
        tags: Mapping[str, str] | None = None,
        source: str | None = None,
    ) -> int:
        """A new version of `folder`'s files, tagged as logad tags it unless `tags`
        are given; `alias` points at it."""
        run_id = uuid.uuid4().hex
        if tags is None:
            tags = {"sha256": sha256(folder / MANIFESTS[name])}
        version = FakeVersion(folder, run_id, source or f"runs:/{run_id}/model", tags)
        self.versions.setdefault(name, []).append(version)
        number = len(self.versions[name])
        self.aliases[name, alias] = number
        return number

    def registry(self) -> Registry:
        return Registry(self.URL, transport=httpx.MockTransport(self._answer))

    def downloads(self) -> int:
        return sum(path.startswith(FILE) for path in self.asked)

    def _answer(self, request: httpx.Request) -> httpx.Response:
        path, params = request.url.path, request.url.params
        self.asked.append(path)
        if self.down:
            raise httpx.ConnectError("connection refused", request=request)
        if path == MODEL:
            if params["name"] not in self.versions:
                return httpx.Response(404, json={"error_code": "RESOURCE_DOES_NOT_EXIST"})
            model: dict[str, Any] = {"name": params["name"]}
            aliases = [
                {"alias": alias, "version": str(number)}
                for (name, alias), number in self.aliases.items()
                if name == params["name"]
            ]
            if aliases:  # MLflow leaves out what is empty
                model["aliases"] = aliases
            return httpx.Response(200, json={"registered_model": model})
        if path == ALIAS_OF:
            number = self.aliases.get((params["name"], params["alias"]))
            if number is None:
                return httpx.Response(400, json={"error_code": "INVALID_PARAMETER_VALUE"})
            return self._version(params["name"], number)
        if path == VERSION:
            return self._version(params["name"], int(params["version"]))
        if path == FILES_OF:
            version = self._run(params["run_id"])
            files = [
                {
                    "path": f"{params['path']}/{f.name}",
                    "is_dir": False,
                    "file_size": f.stat().st_size,
                }
                for f in sorted(version.folder.iterdir())
            ]
            answer = {"root_uri": f"{ARTIFACTS}1/{version.run_id}/artifacts", "files": files}
            return httpx.Response(200, json=self.listing(answer))
        if path.startswith(FILE):  # 1/<run_id>/artifacts/model/<name>
            _, run_id, _, *rest = path.removeprefix(FILE).split("/")
            file = self._run(run_id).folder / rest[-1]
            if file.name in self.broken:
                return httpx.Response(500, text="Internal Server Error")
            if not file.is_file():
                return httpx.Response(404)
            return httpx.Response(200, content=file.read_bytes())
        return httpx.Response(404)

    def _version(self, name: str, number: int) -> httpx.Response:
        version = self.versions[name][number - 1]
        tags = [{"key": key, "value": value} for key, value in version.tags.items()]
        found = {
            "name": name,
            "version": str(number),
            "source": version.source,
            "run_id": version.run_id,
            "status": "READY",
            "tags": tags,
        }
        return httpx.Response(200, json={"model_version": found})

    def _run(self, run_id: str) -> FakeVersion:
        [version] = [v for vs in self.versions.values() for v in vs if v.run_id == run_id]
        return version
