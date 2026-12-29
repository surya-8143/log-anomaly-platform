"""The shop's window model: what a normal minute of each service looks like (ADR 0033).

Each service gets its own model, trained on the normal baseline (ADR 0032,
``windows.parquet``). A window is one service's minute; its **features**, in the order
the detector (task 5.4) rebuilds them from the manifest:

- one count per key the service wrote in training (``key=<key>``);
- ``unseen``: lines with any other key, which the service never wrote in training;
- ``lines``, ``errors``, ``warnings``, ``requests``, ``server_errors``;
- ``duration_p50_ms``, ``duration_p95_ms``, ``duration_max_ms`` of its requests, 0 if none.

**Training and threshold.** The baseline is split in time:

- The first ``train_share`` of its minutes trains the models.
- The rest is held out. The alert threshold of each service is set just above the
  highest score of its held-out normal minutes (by `THRESHOLD_MARGIN`, relative), so
  held-out normal data never alerts, in scikit-learn or in ONNX Runtime. The deployed
  model's is never below `LEAST_THRESHOLD`.
- A held-out minute with an error line is not assumed normal. It is left out of
  the threshold and reported (`unusual`).
- A minute next to a gap (the laptop asleep, the stack stopped) was cut short, so
  it is left out everywhere (`skipped`), and so is any minute labelled with a fault, or as
  not normal (`labelled`).

**Two models per service**, trained on the same minutes:

- **PCA residual** (``weighting="standard"``) is deployed, as one ONNX file per service,
  with two additions (ADR 0095). A request time is measured with a spread of at least
  ``least_duration_spread_ms``, so a fraction of a millisecond cannot alert by itself. And
  a minute always alerts if it has no line, or one the service never wrote in training,
  unless a normal minute was like that (`ALWAYS`).
- **Isolation Forest** is trained for comparison only. Its random splits use only
  features that vary in normal data, so a burst of new error lines is invisible to it.

Two checks show what each model can notice; neither sets a threshold:

- **Probes:** made-up changes to the held-out normal minutes (`PROBES`), such as slower
  requests or a silent service.
- **The dev set:** a labelled export of real faults, by default the chaos checks of
  2026-12-16.

The final evaluation is task 5.6's campaign.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Literal

import numpy as np
import numpy.typing as npt
import polars as pl

from logad.files import sha256, write_json, write_text
from logad.models.base import AnomalyScorer
from logad.models.iforest import IsolationForestScorer
from logad.models.pca import PCAResidual, Surcharge
from logad.shop_registry import download, register_folder

log = logging.getLogger(__name__)

Floats = npt.NDArray[np.float64]
ModelName = Literal["pca", "iforest"]

MODELS: tuple[ModelName, ...] = ("pca", "iforest")
DEPLOYED: ModelName = "pca"
KEY = "key="
UNSEEN = "unseen"
FIELDS = ("lines", "errors", "warnings", "requests", "server_errors")
DURATIONS = ("duration_p50_ms", "duration_p95_ms", "duration_max_ms")
LINES = FIELDS[0]
#: What always alerts, if no normal minute of the service had it: the feature that shows
#: it, when, and in words.
ALWAYS: dict[str, tuple[str, Literal["zero", "positive"], str]] = {
    "silent": (LINES, "zero", "a minute without a line"),
    "never_seen": (UNSEEN, "positive", "a line never written in training"),
}
MANIFEST = "windows.json"
REPORT = "report.json"
ALERT_RULE = "score >= threshold"
THRESHOLD_FROM = (
    "the highest score of the held-out normal baseline minutes, plus 1e-6 of it (at least 1e-6);"
    " never below 1, one spread away from normal"
)
#: The deployed model's threshold is at least this: a minute one spread away from normal,
#: in one feature. Minutes as regular as clockwork would give a threshold near 0, and then
#: a fraction of a millisecond would alert after all (ADR 0095).
LEAST_THRESHOLD = 1.0
#: How far above the highest held-out score the threshold sits, relative (at least this
#: much in absolute terms). Larger than ONNX Runtime's allowed difference from the
#: trained model (``export.PCA_TOLERANCE``), so that minute cannot alert in either.
THRESHOLD_MARGIN = 1e-6

#: Into how many parts the held-out normal minutes are cut by their scores (`normal_of`).
SCORE_PARTS = 10

#: Each window's role in training (`roles`).
TRAIN, CALIBRATE, UNUSUAL, SKIPPED = "train", "calibrate", "unusual", "skipped"


@dataclass(frozen=True)
class WindowSettings:
    """Every setting of the window model (``shop_windows`` in ``params.yaml``)."""

    train_share: float = 0.75  # the first 75 % of the baseline's minutes train
    pca_variance: float = 0.97  # share of normal variance the kept components explain
    least_duration_spread_ms: float = 5.0  # request times count as varying at least this much
    iforest_trees: int = 300
    seed: int = 0

    def __post_init__(self) -> None:
        if not 0.0 < self.train_share < 1.0:
            raise ValueError("train_share must be between 0 and 1")
        if not 0.0 < self.pca_variance < 1.0:
            raise ValueError("pca_variance must be between 0 and 1")
        if self.least_duration_spread_ms < 0.0:
            raise ValueError("least_duration_spread_ms must not be negative")
        if self.iforest_trees < 1:
            raise ValueError("iforest_trees must be at least 1")

    @classmethod
    def from_mapping(cls, settings: Mapping[str, Any] | None) -> WindowSettings:
        """From a dict (YAML). An unknown key raises, so a typo cannot pass silently."""
        values = dict(settings or {})
        unknown = sorted(set(values) - {f.name for f in fields(cls)})
        if unknown:
            raise ValueError(f"unknown shop_windows settings: {unknown}")
        return cls(**values)


# ---------------------------------------------------------------- features


def feature_names(keys: Sequence[str]) -> list[str]:
    """The features of a service whose training keys are `keys`, in order."""
    return [f"{KEY}{key}" for key in keys] + [UNSEEN, *FIELDS, *DURATIONS]


def feature_matrix(windows: pl.DataFrame, keys: Sequence[str]) -> Floats:
    """One row per window, the columns of ``feature_names(keys)``, as float64.

    `windows` has a window's keys as ``logad export`` writes them (one per line), or, with
    a `key_lines` column, each once with its number of lines (``logad training-data``)."""
    column = {key: i for i, key in enumerate(keys)}
    counted = "key_lines" in windows.columns
    lines = pl.col("key_lines") if counted else pl.lit(1, dtype=pl.UInt32)
    written = (
        windows.select(pl.col("keys"), lines.alias("key_lines"))
        .with_row_index("row")
        .explode(["keys", "key_lines"] if counted else ["keys"])
        .group_by("row", "keys")
        .agg(pl.col("key_lines").sum())
    )
    counts = np.zeros((windows.height, len(column) + 1))
    rows = written.get_column("row").to_numpy()
    at = np.array([column.get(key, len(column)) for key in written.get_column("keys")], np.intp)
    np.add.at(counts, (rows, at), written.get_column("key_lines").to_numpy())
    rest = windows.select(
        *(pl.col(name).cast(pl.Float64) for name in FIELDS),
        *(pl.col(name).fill_null(0.0) for name in DURATIONS),
    )
    # Column by column in memory, as polars has it: the sums of a fit, and so the last digits
    # of a model, depend on the order.
    return np.asfortranarray(np.hstack([counts, rest.to_numpy()]))


# ---------------------------------------------------------------- which minutes do what


def window_length(windows: pl.DataFrame) -> timedelta:
    lengths = windows.select((pl.col("end") - pl.col("start")).unique()).to_series()
    if lengths.len() != 1:
        raise ValueError(f"windows of {lengths.len()} different lengths")
    length: timedelta = lengths.item()
    return length


def next_to_gap(windows: pl.DataFrame) -> pl.Series:
    """True for a window whose minute before or after is missing inside the period:
    nothing ran then, so this minute was cut short. The period's own ends are not."""
    step = window_length(windows)
    starts = windows.select(pl.col("start").unique().sort())
    edges = starts.select(
        "start",
        edge=((pl.col("start") - pl.col("start").shift(1)) > step).fill_null(False)
        | ((pl.col("start").shift(-1) - pl.col("start")) > step).fill_null(False),
    )
    return windows.join(edges, on="start", how="left", maintain_order="left").get_column("edge")


def labelled(rows: pl.DataFrame) -> pl.Expr:
    """Which rows overlap a fault or, in what ``logad training-data`` wrote (ADR 0104), are
    of a minute that is not normal."""
    return ~pl.col("normal") if "normal" in rows.columns else pl.col("fault_id").is_not_null()


def roles(windows: pl.DataFrame, train_share: float) -> tuple[pl.DataFrame, datetime]:
    """Adds `role` (train, calibrate, unusual or skipped) to the baseline's windows, and
    returns the first held-out minute."""
    starts = windows.get_column("start").unique().sort()
    if starts.len() < 2:
        raise ValueError("the baseline needs at least two minutes")
    cut: datetime = starts[min(max(int(starts.len() * train_share), 1), starts.len() - 1)]
    edge = next_to_gap(windows)
    role = (
        pl.when(pl.lit(edge) | labelled(windows))
        .then(pl.lit(SKIPPED))
        .when(pl.col("start") < cut)
        .then(pl.lit(TRAIN))
        .when(pl.col("errors") > 0)
        .then(pl.lit(UNUSUAL))
        .otherwise(pl.lit(CALIBRATE))
    )
    return windows.with_columns(role=role), cut


# ---------------------------------------------------------------- probes

#: Made-up changes to held-out normal minutes, to see what each model can notice.
PROBES: dict[str, str] = {
    "barely_slower": "every request 1 ms slower (nobody would notice: should not alert)",
    "slower": "every request 500 ms slower",
    "new_errors": "5 more lines of an error never seen",
    "silent": "silent: no lines at all",
    "double": "twice as many of every line",
    "one_new_line": "one more line, of a kind never seen",
}


def probed(x: Floats, features: Sequence[str], probe: str) -> Floats:
    """The rows of `x` (columns `features`), changed as ``PROBES[probe]`` says."""
    column = {name: i for i, name in enumerate(features)}
    out = x.copy()
    if probe in ("barely_slower", "slower"):
        out[:, [column[name] for name in DURATIONS]] += 1.0 if probe == "barely_slower" else 500.0
    elif probe == "new_errors":
        out[:, [column[name] for name in (UNSEEN, "errors", "lines")]] += 5.0
    elif probe == "one_new_line":
        out[:, [column[name] for name in (UNSEEN, LINES)]] += 1.0
    elif probe == "silent":
        out[:] = 0.0
    elif probe == "double":
        counts = [i for name, i in column.items() if name not in DURATIONS]
        out[:, counts] *= 2.0
    else:
        raise ValueError(f"unknown probe {probe!r}")
    return out


# ---------------------------------------------------------------- the models


def make_scorer(
    model: ModelName, settings: WindowSettings, features: Sequence[str]
) -> AnomalyScorer:
    if model == "pca":
        least = settings.least_duration_spread_ms
        return PCAResidual(
            variance=settings.pca_variance,
            weighting="standard",
            least_spread=[least if name in DURATIONS else 0.0 for name in features],
        )
    return IsolationForestScorer(
        n_estimators=settings.iforest_trees, max_samples=1.0, random_state=settings.seed
    )


@dataclass
class ServiceModel:
    """One model of one service, with the keys it counts and its alert threshold.

    ``surcharges`` are added to the scorer's score (`ALWAYS`)."""

    service: str
    model: ModelName
    keys: list[str]
    scorer: AnomalyScorer
    threshold: float
    surcharges: tuple[Surcharge, ...] = ()

    @property
    def features(self) -> list[str]:
        return feature_names(self.keys)

    @property
    def always(self) -> list[str]:
        """Which of `ALWAYS` hold for this service."""
        mine = {(s.feature, s.when) for s in self.surcharges}
        return [name for name, (feature, when, _) in ALWAYS.items() if (feature, when) in mine]

    def score(self, windows: pl.DataFrame) -> Floats:
        return self.score_rows(feature_matrix(windows, self.keys))

    def score_rows(self, x: Floats) -> Floats:
        """The scores of rows already turned into features."""
        scores = np.asarray(self.scorer.score(x), np.float64)
        for surcharge in self.surcharges:
            scores = scores + surcharge.on(x, self.features)
        return scores

    def alerts(self, windows: pl.DataFrame) -> npt.NDArray[np.bool_]:
        return self.score(windows) >= self.threshold

    def alerts_on(self, x: Floats) -> npt.NDArray[np.bool_]:
        """Alerts for rows already turned into features."""
        return self.score_rows(x) >= self.threshold


def train_service(
    windows: pl.DataFrame, service: str, model: ModelName, settings: WindowSettings
) -> ServiceModel:
    """Fit on the service's `train` windows; threshold from its `calibrate` windows.

    The deployed model also learns which of `ALWAYS` no normal minute had: such a minute
    scores the threshold more, so it always alerts. The residual alone misses both. Quiet
    minutes lie on the way to none, and one new line is one spread of a column that never
    varied, however unusual the line is (ADR 0095)."""
    own = windows.filter(pl.col("service") == service)
    train = own.filter(pl.col("role") == TRAIN)
    held = own.filter(pl.col("role") == CALIBRATE)
    if train.is_empty() or held.is_empty():
        raise ValueError(f"{service}: needs training and held-out normal minutes")
    keys = sorted(set(train.get_column("keys").explode().drop_nulls().to_list()))
    features, x_train = feature_names(keys), feature_matrix(train, keys)
    scorer = make_scorer(model, settings, features).fit(x_train)
    fitted = ServiceModel(service, model, keys, scorer, threshold=0.0)
    fitted.threshold = threshold_above(fitted.score(held))
    if model == DEPLOYED:
        fitted.threshold = max(fitted.threshold, LEAST_THRESHOLD)
        normal = np.vstack([x_train, feature_matrix(held, keys)])
        rules = [Surcharge(name, when, fitted.threshold) for name, when, _ in ALWAYS.values()]
        fitted.surcharges = tuple(r for r in rules if not r.on(normal, features).any())
    return fitted


def threshold_above(scores: Floats) -> float:
    """A threshold that none of `scores` reaches, with `THRESHOLD_MARGIN` to spare."""
    highest = float(scores.max())
    return highest + THRESHOLD_MARGIN * max(abs(highest), 1.0)


def normal_of(model: ServiceModel, windows: pl.DataFrame) -> dict[str, Any]:
    """What the detector compares today with, to notice drift (ADR 0103): how many lines
    of each key the service wrote in its training minutes, and how its model scores the
    held-out normal ones. Their scores are cut into `SCORE_PARTS` parts of as many minutes
    each (as near as it goes): part i holds the scores from ``edges[i - 1]`` to below
    ``edges[i]``."""
    own = windows.filter(pl.col("service") == model.service)
    counts = feature_matrix(own.filter(pl.col("role") == TRAIN), model.keys).sum(axis=0)
    scores = model.score(own.filter(pl.col("role") == CALIBRATE))
    edges = np.quantile(scores, np.arange(1, SCORE_PARTS) / SCORE_PARTS)
    parts = np.bincount(np.searchsorted(edges, scores, side="right"), minlength=SCORE_PARTS)
    return {
        "lines": {key: int(counts[i]) for i, key in enumerate(model.keys)},
        "scores": {"edges": edges.tolist(), "minutes": parts.tolist()},
    }


# ---------------------------------------------------------------- the dev set


@dataclass(frozen=True)
class DevResult:
    """How one model did on the labelled faults of the dev set."""

    model: str
    caught: dict[int, list[str]]  # fault -> the services that alerted during it
    missed: list[int]
    alarms_outside_faults: list[tuple[str, str]]  # (service, minute) alerting with no fault

    @property
    def faults(self) -> int:
        return len(self.caught) + len(self.missed)


def evaluate_dev(models: Mapping[str, ServiceModel], dev: pl.DataFrame, name: str) -> DevResult:
    """Alerts of one model (per service) on the dev windows. A fault is caught if any
    window labelled with it alerts, in any service."""
    scored = [
        dev.filter(pl.col("service") == service).with_columns(
            alert=pl.Series(model.alerts(dev.filter(pl.col("service") == service)))
        )
        for service, model in models.items()
    ]
    frame = pl.concat(scored) if scored else dev.with_columns(alert=pl.lit(False))
    labelled = frame.filter(pl.col("fault_id").is_not_null())
    caught: dict[int, list[str]] = {}
    missed: list[int] = []
    for fault_id, group in sorted(labelled.group_by("fault_id"), key=lambda g: int(g[0][0])):
        services = sorted(set(group.filter(pl.col("alert")).get_column("service").to_list()))
        if services:
            caught[int(fault_id[0])] = services
        else:
            missed.append(int(fault_id[0]))
    outside = frame.filter(pl.col("fault_id").is_null() & pl.col("alert")).sort("start", "service")
    alarms = [(row["service"], row["start"].isoformat()) for row in outside.iter_rows(named=True)]
    return DevResult(name, caught, missed, alarms)


# ---------------------------------------------------------------- training everything


@dataclass
class Trained:
    """Every model of every service, and what the report says about them."""

    models: dict[ModelName, dict[str, ServiceModel]]
    normal: dict[str, dict[str, Any]]  # per service, of the deployed model (`normal_of`)
    report: dict[str, Any] = field(default_factory=dict)


def _scores_of(trained: Mapping[ModelName, Mapping[str, ServiceModel]], rows: pl.DataFrame) -> Any:
    out = []
    for row in rows.iter_rows(named=True):
        one = pl.DataFrame([row], schema=rows.schema)
        entry: dict[str, Any] = {"start": row["start"].isoformat(), "errors": row["errors"]}
        for name, by_service in trained.items():
            model = by_service[row["service"]]
            score = float(model.score(one)[0])
            entry[name] = {"score": round(score, 4), "alert": score >= model.threshold}
        out.append(entry)
    return out


def train_windows(
    baseline: pl.DataFrame,
    settings: WindowSettings,
    dev: pl.DataFrame | None = None,
    dev_faults: Sequence[Mapping[str, Any]] = (),
) -> Trained:
    """Both models for every service of the baseline, and how they did on the dev set."""
    windows, cut = roles(baseline, settings.train_share)
    services = sorted(windows.get_column("service").unique().to_list())
    models: dict[ModelName, dict[str, ServiceModel]] = {
        name: {service: train_service(windows, service, name, settings) for service in services}
        for name in MODELS
    }
    per_service: dict[str, Any] = {}
    for service in services:
        own = windows.filter(pl.col("service") == service)
        counted = dict(own.group_by("role").len().iter_rows())
        pca = models["pca"][service].scorer
        held = feature_matrix(own.filter(pl.col("role") == CALIBRATE), models["pca"][service].keys)
        features = models["pca"][service].features
        per_service[service] = {
            "windows": {
                role: int(counted.get(role, 0)) for role in (TRAIN, CALIBRATE, UNUSUAL, SKIPPED)
            },
            "keys": len(models["pca"][service].keys),
            "features": len(models["pca"][service].features),
            "pca_components": int(getattr(pca, "n_components_", 0)),
            "thresholds": {name: models[name][service].threshold for name in MODELS},
            "always_alerts": models[DEPLOYED][service].always,
            "unusual": _scores_of(models, own.filter(pl.col("role") == UNUSUAL)),
            "probes": {
                probe: {
                    name: float(
                        models[name][service].alerts_on(probed(held, features, probe)).mean()
                    )
                    for name in MODELS
                }
                for probe in PROBES
            },
        }
    report: dict[str, Any] = {
        "settings": asdict(settings),
        "deployed": DEPLOYED,
        "window_s": int(window_length(baseline).total_seconds()),
        "baseline": {
            "since": baseline.get_column("start").min().isoformat(),  # type: ignore[union-attr]
            "until": baseline.get_column("end").max().isoformat(),  # type: ignore[union-attr]
            "held_out_from": cut.isoformat(),
        },
        "services": per_service,
        "dev": None,
    }
    if dev is not None:
        results = {name: evaluate_dev(models[name], dev, name) for name in MODELS}
        scenario = {int(f["id"]): f for f in dev_faults}
        faults = sorted({fid for r in results.values() for fid in [*r.caught, *r.missed]})
        report["dev"] = {
            "since": dev.get_column("start").min().isoformat(),  # type: ignore[union-attr]
            "until": dev.get_column("end").max().isoformat(),  # type: ignore[union-attr]
            "windows": dev.height,
            "quiet_windows": int(dev.get_column("fault_id").is_null().sum()),
            "faults": [
                {
                    "id": fid,
                    "scenario": scenario.get(fid, {}).get("scenario"),
                    "status": scenario.get(fid, {}).get("status"),
                    **{name: results[name].caught.get(fid, []) for name in MODELS},
                }
                for fid in faults
            ],
            "models": {
                name: {
                    "faults_caught": len(r.caught),
                    "faults": r.faults,
                    "alarms_outside_faults": [list(a) for a in r.alarms_outside_faults],
                }
                for name, r in results.items()
            },
        }
    normal = {service: normal_of(model, windows) for service, model in models[DEPLOYED].items()}
    return Trained(models, normal, report)


# ---------------------------------------------------------------- ONNX


def export_deployed(
    trained: Trained, out_dir: Path, check: pl.DataFrame, baseline_sha256: str
) -> dict[str, Any]:
    """Each service's deployed model as ONNX, checked against the original on the
    `check` windows (the baseline's and the dev set's), and the manifest the detector
    reads (``windows.json``)."""
    from logad.export import PCA_TOLERANCE, ParityError, pca_graph, save_onnx
    from logad.runtime import PCARuntime
    from logad.tracking import git_commit

    out_dir.mkdir(parents=True, exist_ok=True)
    report = trained.report
    entries: dict[str, Any] = {}
    parity: dict[str, Any] = {}
    for service, model in trained.models[DEPLOYED].items():
        if not isinstance(model.scorer, PCAResidual):
            raise TypeError(f"{service}: only PCA residual models are exported")
        path = out_dir / f"{service}.onnx"
        metadata = {
            "service": service,
            "threshold": model.threshold,
            "window_s": report["window_s"],
        }
        save_onnx(pca_graph(model.scorer, model.features, metadata, model.surcharges), path)
        own = check.filter(pl.col("service") == service)
        expected = model.score(own)
        got = PCARuntime(path, threads=0).score_counts(feature_matrix(own, model.keys))
        diff = np.abs(expected - got)
        parity[service] = {
            "windows": own.height,
            "max_rel_score_diff": float((diff / np.maximum(np.abs(expected), 1.0)).max(initial=0)),
            "alerts_differing": int(
                np.sum((expected >= model.threshold) != (got >= model.threshold))
            ),
        }
        if (
            parity[service]["max_rel_score_diff"] > PCA_TOLERANCE
            or parity[service]["alerts_differing"]
        ):
            raise ParityError(
                f"{service}: ONNX Runtime disagrees with the model: {parity[service]}"
            )
        entries[service] = {
            "file": path.name,
            "sha256": sha256(path),
            "threshold": model.threshold,
            "always_alerts": model.always,
            "features": model.features,
            "normal": trained.normal[service],
        }
    manifest = {
        "model": DEPLOYED,
        "title": PCAResidual.title,
        "window_s": report["window_s"],
        "alert_rule": ALERT_RULE,
        "threshold_from": THRESHOLD_FROM,
        "features": (
            "key=<key>: the window's lines with that key; unseen: its lines with any other"
            " key; lines, errors, warnings, requests, server_errors: its counts;"
            " duration_*_ms: its requests' durations, 0 if it has none"
        ),
        "always_alerts": {
            name: f"{words}: scores the threshold more, if no normal minute had one"
            for name, (_, _, words) in ALWAYS.items()
        },
        "least_duration_spread_ms": report["settings"]["least_duration_spread_ms"],
        "normal": (
            "lines: how many of each key the training minutes had; scores: the held-out normal"
            " minutes, counted in the parts that the edges cut their scores into"
        ),
        "services": entries,
        "baseline": {**report["baseline"], "windows_sha256": baseline_sha256},
        "parity": parity,
        "git_commit": git_commit() or "unknown",
    }
    write_json(out_dir / MANIFEST, manifest)
    report["parity"] = parity
    return manifest


def keys_of(features: Sequence[str]) -> list[str]:
    """The keys a manifest's feature list counts; `feature_names` of them gives it back."""
    keys = [name[len(KEY) :] for name in features if name.startswith(KEY)]
    if feature_names(keys) != list(features):
        raise ValueError("not a window model's feature list")
    return keys


# ---------------------------------------------------------------- the pipeline stage


def read_export(folder: Path) -> tuple[pl.DataFrame, dict[str, Any]]:
    """An export's windows and summary (``logad export``)."""
    windows = pl.read_parquet(folder / "windows.parquet")
    summary: dict[str, Any] = json.loads((folder / "summary.json").read_text(encoding="utf-8"))
    return windows, summary


def metrics_of(report: Mapping[str, Any]) -> dict[str, Any]:
    """The numbers DVC compares between runs (``task ml:metrics``)."""
    services = report["services"]
    metrics: dict[str, Any] = {
        "thresholds": {s: dict(v["thresholds"]) for s, v in services.items()},
        "unusual_minutes_alerted": {
            name: sum(u[name]["alert"] for v in services.values() for u in v["unusual"])
            for name in MODELS
        },
    }
    if report["dev"] is not None:
        models = report["dev"]["models"]
        metrics["dev_faults"] = next(iter(models.values()))["faults"]
        metrics["dev_faults_caught"] = {n: m["faults_caught"] for n, m in models.items()}
        metrics["dev_alarms_outside_faults"] = {
            n: len(m["alarms_outside_faults"]) for n, m in models.items()
        }
    return metrics


def train_shop_windows(
    baseline_dir: Path,
    out_dir: Path,
    metrics_path: Path,
    settings: WindowSettings,
    *,
    dev_dir: Path | None = None,
    results_path: Path | None = None,
) -> dict[str, Any]:
    """Train both models on the baseline, export the deployed one, and write the report,
    the metrics and (optionally) the results page."""
    baseline, summary = read_export(baseline_dir)
    if summary.get("faults"):
        log.warning("the baseline has faults: their minutes are skipped")
    dev, dev_faults = None, []
    if dev_dir is not None:
        dev, dev_summary = read_export(dev_dir)
        dev_faults = dev_summary.get("faults", [])
    trained = train_windows(baseline, settings, dev, dev_faults)
    check = baseline if dev is None else pl.concat([baseline, dev], how="vertical_relaxed")
    digest = sha256(baseline_dir / "windows.parquet")
    export_deployed(trained, out_dir, check, digest)
    report = trained.report
    report["baseline"] = {
        **report["baseline"],
        "folder": baseline_dir.as_posix(),
        "windows_sha256": digest,
    }
    if report["dev"] is not None and dev_dir is not None:
        report["dev"] = {"folder": dev_dir.as_posix(), **report["dev"]}
    write_json(out_dir / REPORT, report)
    metrics_path.parent.mkdir(parents=True, exist_ok=True)
    write_json(metrics_path, metrics_of(report))
    if results_path is not None:
        results_path.parent.mkdir(parents=True, exist_ok=True)
        write_text(results_path, results_markdown(report))
    return report


# ---------------------------------------------------------------- the results page


def _minute(iso: str) -> str:
    return iso[11:16]


def _services_that_always(name: str, services: Mapping[str, Any]) -> str:
    """The services in which this one of `ALWAYS` holds, in words."""
    holds = [service for service, s in services.items() if name in s["always_alerts"]]
    if not holds:
        return "no service: each had a normal minute like that"
    return f"{', '.join(holds)}: no normal minute had one"


def results_markdown(report: Mapping[str, Any]) -> str:
    """docs/results/shop-windows.md, from the report (never edited by hand)."""
    base = report["baseline"]
    services = report["services"]
    lines = [
        "# The shop's window model",
        "",
        "<!-- Written by `task ml:train-shop` from ml/data/models/shop_windows/report.json;"
        " do not edit by hand. -->",
        "",
        "Each service's minutes, as a vector of line counts per key, error counts and request"
        " times, scored by a model trained on the normal baseline"
        " ([results](shop-baseline.md)). PCA residual is deployed; Isolation Forest is trained"
        " on the same minutes for comparison. Why, and how the threshold is set:"
        " [ADR 0033](../adr/0033-shop-window-model.md); request times and silence:"
        " [ADR 0095](../adr/0095-what-the-window-model-must-not-mind.md).",
        "",
        "## Training",
        "",
        f"- **Baseline:** {base['since']} to {base['until']}; the last"
        f" {round((1 - report['settings']['train_share']) * 100)} % is held out"
        f" (from {base['held_out_from']}).",
        "- **Threshold:** just above the highest score of each service's held-out normal"
        " minutes, so held-out normal data never alerts, and at least"
        f" {LEAST_THRESHOLD:g}: one spread away from normal.",
        f"- **Request times** count as varying by at least"
        f" {report['settings']['least_duration_spread_ms']:g} ms, so a fraction of a"
        " millisecond cannot alert by itself.",
        *(
            f"- **Always alerts:** {words}, in {_services_that_always(name, services)}."
            for name, (_, _, words) in ALWAYS.items()
        ),
        "",
        "| Service | Training minutes | Held-out normal | Unusual | Skipped | Keys | PCA components"
        " | Threshold, PCA | Threshold, Isolation Forest |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for service, s in services.items():
        w = s["windows"]
        lines.append(
            f"| {service} | {w[TRAIN]:,} | {w[CALIBRATE]:,} | {w[UNUSUAL]} | {w[SKIPPED]}"
            f" | {s['keys']} | {s['pca_components']} | {s['thresholds']['pca']:.4f}"
            f" | {s['thresholds']['iforest']:.4f} |"
        )
    lines += [
        "",
        "_Unusual_: held-out minutes with an error line, which are not assumed normal."
        " _Skipped_: minutes next to a gap in the run (cut short), or labelled with a fault.",
    ]
    unusual = [(svc, u) for svc, s in services.items() for u in s["unusual"]]
    if unusual:
        lines += ["", "| Unusual minute | Service | Errors | PCA | Isolation Forest |"]
        lines += ["| --- | --- | --- | --- | --- |"]
        for service, u in unusual:
            verdict = {n: "alert" if u[n]["alert"] else "no alert" for n in MODELS}
            lines.append(
                f"| {u['start']} | {service} | {u['errors']} | {verdict['pca']}"
                f" | {verdict['iforest']} |"
            )
    lines += [
        "",
        "## Made-up faults",
        "",
        "Each service's held-out normal minutes, changed on purpose. The share of them that alert:",
        "",
        "| Service | Change | PCA | Isolation Forest |",
        "| --- | --- | --- | --- |",
    ]
    for service, s in services.items():
        for probe, shares in s["probes"].items():
            lines.append(
                f"| {service} | {PROBES[probe]} | {shares['pca']:.0%} | {shares['iforest']:.0%} |"
            )
    dev = report["dev"]
    if dev is not None:
        models = dev["models"]
        lines += [
            "",
            "## Real faults (the dev set)",
            "",
            f"The chaos checks of {dev['since'][:10]}, {_minute(dev['since'])} to"
            f" {_minute(dev['until'])} UTC: {dev['windows']} service-minutes, of which"
            f" {dev['quiet_windows']} overlap no fault. A fault is caught when a window"
            " labelled with it alerts, in any service. This set never sets a threshold;"
            " the evaluation is task 5.6's campaign.",
            "",
            "| Fault | Scenario | Status | PCA alerted in | Isolation Forest alerted in |",
            "| --- | --- | --- | --- | --- |",
        ]
        for f in dev["faults"]:
            cells = [", ".join(f[n]) if f[n] else "**missed**" for n in MODELS]
            lines.append(
                f"| {f['id']} | {f['scenario']} | {f['status']} | {cells[0]} | {cells[1]} |"
            )
        lines += ["", "| Model | Faults caught | Alarms outside faults |", "| --- | --- | --- |"]
        for name in MODELS:
            m = models[name]
            alarms = m["alarms_outside_faults"]
            where = ", ".join(f"{svc} {_minute(at)}" for svc, at in alarms)
            lines.append(
                f"| {'PCA residual' if name == 'pca' else 'Isolation Forest'}"
                f" | {m['faults_caught']} of {m['faults']}"
                f" | {len(alarms)}{f' ({where})' if where else ''} |"
            )
    parity = report.get("parity", {})
    if parity:
        lines += [
            "",
            "## The deployed files",
            "",
            "One ONNX file per service and `windows.json` (features, thresholds), in"
            " `ml/data/models/shop_windows/`. ONNX Runtime gives the same scores as the trained"
            " model on every baseline and dev minute:",
            "",
            "| Service | Minutes compared | Largest relative difference | Alerts differing |",
            "| --- | --- | --- | --- |",
        ]
        for service, p in parity.items():
            lines.append(
                f"| {service} | {p['windows']:,} | {p['max_rel_score_diff']:.1e}"
                f" | {p['alerts_differing']} |"
            )
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- the registry

REGISTERED_MODEL = "shop_windows"
DESCRIPTION = (
    "The demo shop's window model (ADR 0033): one PCA residual ONNX file per service, and"
    " windows.json with each service's features and threshold. Alert when a service's"
    " minute scores >= its threshold. Use models:/shop_windows@champion."
)


def version_tags(model_dir: Path) -> dict[str, str]:
    """What a service, or a person, needs to know about a version; checks the files."""
    manifest = json.loads((model_dir / MANIFEST).read_text(encoding="utf-8"))
    for service, entry in manifest["services"].items():
        if sha256(model_dir / entry["file"]) != entry["sha256"]:
            raise ValueError(f"{service}: {entry['file']} does not match windows.json")
    base = manifest["baseline"]
    tags = {
        "model": manifest["model"],
        "title": manifest["title"],
        "format": "onnx",
        "sha256": sha256(model_dir / MANIFEST),
        "dataset": "shop baseline",
        "baseline": f"{base['since']} to {base['until']}",
        "baseline_windows_sha256": base["windows_sha256"],
        "alert_rule": manifest["alert_rule"],
        "threshold_from": manifest["threshold_from"],
        "git_commit": manifest["git_commit"],
        **{
            f"threshold.{service}": f"{entry['threshold']:.6g}"
            for service, entry in manifest["services"].items()
        },
    }
    report_path = model_dir / REPORT
    if report_path.is_file():
        dev = json.loads(report_path.read_text(encoding="utf-8")).get("dev")
        if dev is not None:
            mine = dev["models"][manifest["model"]]
            tags["dev_faults_caught"] = f"{mine['faults_caught']}/{mine['faults']}"
    return tags


def register(model_dir: Path, *, uri: str) -> int:
    """Register the exported files as a version and point `champion` at it
    (``shop_registry``). The same files again keep their version."""
    tags = version_tags(model_dir)
    return register_folder(
        model_dir,
        name=REGISTERED_MODEL,
        description=DESCRIPTION,
        tags=tags,
        version_description=f"{tags['title']} per service, ONNX; baseline {tags['baseline']}.",
        uri=uri,
    )


@dataclass(frozen=True)
class FetchedWindows:
    """A registered version, downloaded and checked."""

    version: int
    tags: dict[str, str]
    folder: Path
    manifest: dict[str, Any]

    def score(self, service: str, windows: pl.DataFrame) -> Floats:
        """The service's scores for `windows`, with ONNX Runtime, as the detector will."""
        from logad.runtime import PCARuntime

        entry = self.manifest["services"][service]
        runtime = PCARuntime(self.folder / entry["file"], threads=0)
        return runtime.score_counts(feature_matrix(windows, keys_of(entry["features"])))


def fetch(alias: str, dest: Path, *, uri: str) -> FetchedWindows:
    """Download the version an alias points at, and check every file against its tags."""
    version, tags, folder = download(REGISTERED_MODEL, alias, dest, uri=uri)
    if sha256(folder / MANIFEST) != tags["sha256"]:
        raise ValueError(f"{folder / MANIFEST}: does not match version {version}")
    version_tags(folder)  # every ONNX file matches windows.json
    manifest = json.loads((folder / MANIFEST).read_text(encoding="utf-8"))
    return FetchedWindows(version, tags, folder, manifest)
