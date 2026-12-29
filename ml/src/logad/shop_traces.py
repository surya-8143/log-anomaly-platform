"""The shop's trace model: which lines a normal request writes (ADR 0034).

A trace (ADR 0032, ``traces.parquet``) is one request of a shopper, through every
service it called. Its **pattern** is its keys, sorted: which lines it wrote and how
many of each, not in which order.

- Across services, the order of lines is not reliable. A called service writes its
  "request completed" line after it has sent its answer, so the caller may write
  first, and the VM's clock can step between two lines.
- A fault changes which lines a request writes (a 503, an error), not their order.

**The deployed model is a lookup:** the patterns of the baseline's normal training
traces. A trace alerts when its pattern is not one of them, which includes every
trace with a line never seen in training.

**LogBERT-lite** (ADR 0012) is trained on the same patterns, for comparison only.
It hides each line in turn and guesses it from the others. A trace's **surprise** is
the sum, over its lines, of ``-ln p`` of the true line. It alerts when the trace has
a line never seen in training (which it can never guess), or when its surprise is
above every held-out normal trace's.

The split is the window model's (``shop_windows.roles``): the first ``train_share``
of the baseline's minutes train, the rest is held out. Traces with an error line are
not assumed normal, and traces next to a gap or the period's edges (cut short) are
left out. Two checks show what each model can notice; neither sets anything:

- **Probes:** held-out normal traces changed on purpose (`PROBES`).
- **The dev set:** a labelled export of real faults, by default the chaos checks of
  2026-12-16.
"""

from __future__ import annotations

import json
import logging
import time
from collections import Counter
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field, fields
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

import numpy as np
import numpy.typing as npt
import polars as pl

from logad import shop_windows
from logad.files import sha256, write_json, write_text
from logad.sequences import Floats, Vocabulary, masked_surprise, with_end
from logad.shop_registry import download, register_folder

log = logging.getLogger(__name__)

Alerts = npt.NDArray[np.bool_]
ModelName = Literal["lookup", "logbert"]

MODELS: tuple[ModelName, ...] = ("lookup", "logbert")
DEPLOYED: ModelName = "lookup"
TITLES: dict[ModelName, str] = {"lookup": "Known patterns", "logbert": "LogBERT-lite"}
MANIFEST = "traces.json"
REPORT = "report.json"
PATTERN_RULE = "a trace's keys, sorted (which lines it wrote and how many of each)"
ALERT_RULE = "the trace's pattern is not one of the known patterns"
TRAIN, CALIBRATE, UNUSUAL, SKIPPED = (
    shop_windows.TRAIN,
    shop_windows.CALIBRATE,
    shop_windows.UNUSUAL,
    shop_windows.SKIPPED,
)

#: LogBERT-lite's settings for the shop: smaller than HDFS's (ADR 0012), so that it
#: trains on the laptop's CPU in about a minute. Traces are at most 10 lines long.
LOGBERT: dict[str, Any] = {
    "d_model": 64,
    "heads": 4,
    "layers": 2,
    "ff_dim": 128,
    "max_len": 32,
    "epochs": 10,
    "samples_per_epoch": 32_768,
}


@dataclass(frozen=True)
class TraceSettings:
    """Every setting of the trace model (``shop_traces`` in ``params.yaml``)."""

    train_share: float = 0.75  # as the window model's, so both hold out the same minutes
    logbert: Mapping[str, Any] = field(default_factory=lambda: dict(LOGBERT))

    def __post_init__(self) -> None:
        if not 0.0 < self.train_share < 1.0:
            raise ValueError("train_share must be between 0 and 1")

    @classmethod
    def from_mapping(cls, settings: Mapping[str, Any] | None) -> TraceSettings:
        """From a dict (YAML). An unknown key raises, so a typo cannot pass silently."""
        values = dict(settings or {})
        unknown = sorted(set(values) - {f.name for f in fields(cls)})
        if unknown:
            raise ValueError(f"unknown shop_traces settings: {unknown}")
        if "logbert" in values:
            values["logbert"] = {**LOGBERT, **values["logbert"]}
        return cls(**values)


# ---------------------------------------------------------------- patterns and roles


def with_patterns(traces: pl.DataFrame) -> pl.DataFrame:
    """Adds `pattern`: the trace's keys, sorted (by code point, as Python's ``sorted``)."""
    return traces.with_columns(pattern=pl.col("keys").list.sort())


def roles(
    traces: pl.DataFrame, windows: pl.DataFrame, train_share: float
) -> tuple[pl.DataFrame, datetime]:
    """Adds `role` to the baseline's traces, with the window model's split, and returns
    the first held-out minute.

    - **skipped:** labelled with a fault (or as not normal), or starting or ending in a
      minute next to a gap or at either end of the period (such a trace may have been cut
      short);
    - **unusual:** it has an error line;
    - **train**, or **calibrate** (held-out normal), by the minute it starts in.
    """
    _, cut = shop_windows.roles(windows, train_share)
    every = f"{int(shop_windows.window_length(windows).total_seconds())}s"
    starts = windows.get_column("start")
    edges = pl.concat(
        [
            windows.filter(shop_windows.next_to_gap(windows)).get_column("start"),
            pl.Series([starts.min(), starts.max()], dtype=starts.dtype),
        ]
    ).unique()
    near_edge = pl.col("start").dt.truncate(every).is_in(edges.implode()) | pl.col(
        "end"
    ).dt.truncate(every).is_in(edges.implode())
    role = (
        pl.when(near_edge | shop_windows.labelled(traces))
        .then(pl.lit(SKIPPED))
        .when(pl.col("errors") > 0)
        .then(pl.lit(UNUSUAL))
        .when(pl.col("start") < cut)
        .then(pl.lit(TRAIN))
        .otherwise(pl.lit(CALIBRATE))
    )
    return with_patterns(traces).with_columns(role=role), cut


def per_trace(frame: pl.DataFrame, score: Callable[[list[list[str]]], Any]) -> Any:
    """`score` of every trace's pattern, computed once per distinct pattern."""
    distinct = frame.select("pattern").unique(maintain_order=True).with_row_index("row")
    values = np.asarray(score(distinct.get_column("pattern").to_list()))
    rows = frame.join(distinct, on="pattern", how="left", maintain_order="left")
    return values[rows.get_column("row").to_numpy()]


def counted(frame: pl.DataFrame) -> pl.DataFrame:
    """Each distinct pattern and how many traces had it: most common first, then by keys
    (so a re-run sees them in the same order). A row is a trace or, with a `traces` column
    (``logad training-data``), as many as that."""
    n = pl.col("traces").cast(pl.Int64).sum() if "traces" in frame.columns else pl.len()
    return (
        frame.group_by("pattern")
        .agg(n=n)
        .with_columns(text=pl.col("pattern").list.join("\n"))
        .sort(["n", "text"], descending=[True, False])
        .drop("text")
    )


# ---------------------------------------------------------------- the two models


@dataclass(frozen=True)
class Lookup:
    """The deployed model: the patterns of normal training traces, with their counts."""

    patterns: dict[tuple[str, ...], int]

    @classmethod
    def fit(cls, train: pl.DataFrame) -> Lookup:
        return cls({tuple(p): int(n) for p, n in counted(train).iter_rows()})

    @property
    def keys(self) -> list[str]:
        return sorted({key for pattern in self.patterns for key in pattern})

    def alerts_on(self, patterns: Sequence[Sequence[str]]) -> Alerts:
        return np.array([tuple(p) not in self.patterns for p in patterns], dtype=bool)

    def alerts(self, traces: pl.DataFrame) -> Alerts:
        return np.asarray(per_trace(traces, self.alerts_on), dtype=bool)


@dataclass
class LogBERTComparison:
    """LogBERT-lite on the same patterns (never deployed): surprise and its threshold."""

    keys: list[str]
    model: Any  # logad.logbert.LogBERTNet; PyTorch is imported only to train
    max_len: int
    fit_seconds: float
    losses: list[float]
    threshold: float = 0.0

    @property
    def vocab(self) -> Vocabulary:
        return Vocabulary(tuple(range(len(self.keys))), end_token=True)

    def surprise_of(self, patterns: Sequence[Sequence[str]]) -> tuple[Floats, Floats]:
        """Each pattern's surprise (over its known lines) and its lines never seen."""
        from logad.logbert import logits_of

        index = {key: i for i, key in enumerate(self.keys)}
        ids = [[index.get(key, -1) for key in p] for p in patterns]
        return masked_surprise(
            lambda t: logits_of(self.model, t), self.vocab, ids, self.model.mask_token, self.max_len
        )

    def alerts_on(self, patterns: Sequence[Sequence[str]]) -> Alerts:
        surprise, unseen = self.surprise_of(patterns)
        return np.asarray((unseen > 0) | (surprise >= self.threshold), dtype=bool)

    def alerts(self, traces: pl.DataFrame) -> Alerts:
        return np.asarray(per_trace(traces, self.alerts_on), dtype=bool)


def train_logbert(
    train: pl.DataFrame, held: pl.DataFrame, settings: TraceSettings
) -> LogBERTComparison:
    """Fit on the training traces' patterns, each drawn as often as it occurs; the
    threshold sits just above the surprise of every held-out normal trace."""
    from logad import logbert

    config = logbert.LogBERTSettings.from_mapping(settings.logbert)
    patterns = counted(train)
    keys = sorted(set(train.get_column("pattern").explode().to_list()))
    model = LogBERTComparison(keys, None, config.max_len, 0.0, [])
    index = {key: i for i, key in enumerate(keys)}
    vocab = model.vocab
    tokens = [
        with_end(vocab.encode([index[k] for k in p]), vocab.end, config.max_len)
        for p in patterns.get_column("pattern").to_list()
    ]
    started = time.perf_counter()
    model.model, model.losses = logbert.fit(
        tokens, patterns.get_column("n").to_list(), vocab, config
    )
    model.fit_seconds = round(time.perf_counter() - started, 1)
    both = per_trace(held, lambda p: np.stack(model.surprise_of(p), axis=1))
    surprise, unseen = both[:, 0], both[:, 1]
    normal = surprise[unseen == 0]
    if normal.size == 0:
        raise ValueError("no held-out normal trace has only known lines")
    model.threshold = shop_windows.threshold_above(normal)
    return model


# ---------------------------------------------------------------- probes


PROBE_KEY = "shop-probe | error | a line never seen"

#: Changes made to held-out normal traces of 2 lines or more, in their time order.
PROBES: dict[str, str] = {
    "dropped": "one line missing",
    "twice": "one line written twice",
    "unseen": "one line replaced by a line never seen",
    "cut_short": "the second half missing",
}


def probed(keys: Sequence[str], probe: str) -> list[str]:
    """A trace's keys in time order, changed as ``PROBES[probe]`` says (at the middle)."""
    k = list(keys)
    middle = len(k) // 2
    if probe == "dropped":
        return k[:middle] + k[middle + 1 :]
    if probe == "twice":
        return k[: middle + 1] + k[middle:]
    if probe == "unseen":
        return [*k[:middle], PROBE_KEY, *k[middle + 1 :]]
    if probe == "cut_short":
        return k[:middle]
    raise ValueError(f"unknown probe {probe!r}")


def probe_shares(
    models: Mapping[ModelName, Lookup | LogBERTComparison], held: pl.DataFrame
) -> dict[str, dict[str, float]]:
    """For each probe and model: the share of the changed traces that alert."""
    multi = held.filter(pl.col("length") >= 2)
    out: dict[str, dict[str, float]] = {}
    for probe in PROBES:
        changed = with_patterns(
            pl.DataFrame(
                {"keys": [probed(k, probe) for k in multi.get_column("keys").to_list()]},
                schema={"keys": pl.List(pl.String)},
            )
        )
        out[probe] = {name: float(m.alerts(changed).mean()) for name, m in models.items()}
    return out


# ---------------------------------------------------------------- the dev set


@dataclass(frozen=True)
class DevResult:
    """How one model did on the labelled faults of the dev set."""

    model: str
    caught: dict[int, int]  # fault -> its traces that alerted
    missed: list[int]
    alarms_outside_faults: list[tuple[str, list[str]]]  # (start, pattern) with no fault

    @property
    def faults(self) -> int:
        return len(self.caught) + len(self.missed)


def evaluate_dev(alerts: Alerts, dev: pl.DataFrame, name: str) -> DevResult:
    """A fault is caught if any trace labelled with it alerts."""
    frame = dev.with_columns(alert=pl.Series(alerts, dtype=pl.Boolean))
    caught: dict[int, int] = {}
    missed: list[int] = []
    labelled = frame.filter(pl.col("fault_id").is_not_null())
    for (fault_id,), group in sorted(labelled.group_by("fault_id"), key=lambda g: int(g[0][0])):
        n = int(group.get_column("alert").sum())
        if n:
            caught[int(fault_id)] = n
        else:
            missed.append(int(fault_id))
    outside = frame.filter(pl.col("fault_id").is_null() & pl.col("alert")).sort("start")
    alarms = [(r["start"].isoformat(), list(r["pattern"])) for r in outside.iter_rows(named=True)]
    return DevResult(name, caught, missed, alarms)


def new_lines(rows: pl.DataFrame, known: Collection[str], top: int = 3) -> list[str]:
    """The keys never seen in training that most of `rows` wrote (then by text)."""
    counts = Counter(
        k for p in rows.get_column("pattern").to_list() for k in set(p) if k not in known
    )
    return [k for k, _ in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:top]]


# ---------------------------------------------------------------- training everything


@dataclass
class Trained:
    lookup: Lookup
    logbert: LogBERTComparison
    report: dict[str, Any]

    @property
    def models(self) -> dict[ModelName, Lookup | LogBERTComparison]:
        return {"lookup": self.lookup, "logbert": self.logbert}


def _verdicts(models: Mapping[ModelName, Lookup | LogBERTComparison], rows: pl.DataFrame) -> Any:
    alerts = {name: m.alerts(rows) for name, m in models.items()}
    return [
        {
            "start": row["start"].isoformat(),
            "errors": row["errors"],
            "keys": list(row["keys"]),
            **{name: bool(alerts[name][i]) for name in models},
        }
        for i, row in enumerate(rows.iter_rows(named=True))
    ]


def train_traces(
    traces: pl.DataFrame,
    windows: pl.DataFrame,
    settings: TraceSettings,
    dev: pl.DataFrame | None = None,
    dev_faults: Sequence[Mapping[str, Any]] = (),
) -> Trained:
    """Both models on the baseline's traces, and how each does on held-out data,
    probes and the dev set."""
    with_roles, cut = roles(traces, windows, settings.train_share)
    train = with_roles.filter(pl.col("role") == TRAIN)
    held = with_roles.filter(pl.col("role") == CALIBRATE)
    if train.is_empty() or held.is_empty():
        raise ValueError("needs training and held-out normal traces")
    lookup = Lookup.fit(train)
    logbert = train_logbert(train, held, settings)
    models: dict[ModelName, Lookup | LogBERTComparison] = {"lookup": lookup, "logbert": logbert}
    counts = dict(with_roles.group_by("role").len().iter_rows())
    report: dict[str, Any] = {
        "settings": {"train_share": settings.train_share, "logbert": dict(settings.logbert)},
        "deployed": DEPLOYED,
        "pattern_rule": PATTERN_RULE,
        "baseline": {
            "since": windows.get_column("start").min().isoformat(),  # type: ignore[union-attr]
            "until": windows.get_column("end").max().isoformat(),  # type: ignore[union-attr]
            "held_out_from": cut.isoformat(),
        },
        "traces": {role: int(counts.get(role, 0)) for role in (TRAIN, CALIBRATE, UNUSUAL, SKIPPED)},
        "patterns": len(lookup.patterns),
        "keys": len(lookup.keys),
        "held_out_patterns": int(held.get_column("pattern").n_unique()),
        # The same question for the keys in time order: how often order alone is new.
        "held_out_new_orders": int(
            (~held.get_column("keys").is_in(train.get_column("keys").unique().implode())).sum()
        ),
        "models": {
            name: {"held_out_alerts": int(m.alerts(held).sum())} for name, m in models.items()
        },
        "logbert": {
            "threshold": logbert.threshold,
            "fit_seconds": logbert.fit_seconds,
            "final_loss": logbert.losses[-1],
        },
        "unusual": _verdicts(models, with_roles.filter(pl.col("role") == UNUSUAL)),
        "probes": probe_shares(models, held),
        "dev": None,
    }
    if dev is not None:
        dev = with_patterns(dev)
        alerts = {name: m.alerts(dev) for name, m in models.items()}
        results = {name: evaluate_dev(alerts[name], dev, name) for name in models}
        flagged = dev.filter(pl.Series(alerts[DEPLOYED], dtype=pl.Boolean))
        known = set(lookup.keys)
        scenario = {int(f["id"]): f for f in dev_faults}
        faults = sorted({fid for r in results.values() for fid in [*r.caught, *r.missed]})
        report["dev"] = {
            "since": dev.get_column("start").min().isoformat(),  # type: ignore[union-attr]
            "until": dev.get_column("end").max().isoformat(),  # type: ignore[union-attr]
            "traces": dev.height,
            "quiet_traces": int(dev.get_column("fault_id").is_null().sum()),
            "faults": [
                {
                    "id": fid,
                    "scenario": scenario.get(fid, {}).get("scenario"),
                    "status": scenario.get(fid, {}).get("status"),
                    "traces": int((dev.get_column("fault_id") == fid).sum()),
                    **{name: results[name].caught.get(fid, 0) for name in MODELS},
                    # What made the deployed model's alerts, so a reader can tell causes apart.
                    "new_lines": new_lines(flagged.filter(pl.col("fault_id") == fid), known),
                }
                for fid in faults
            ],
            "models": {
                name: {
                    "faults_caught": len(r.caught),
                    "faults": r.faults,
                    "alarms_outside_faults": [
                        {"start": at, "keys": keys} for at, keys in r.alarms_outside_faults
                    ],
                }
                for name, r in results.items()
            },
        }
    return Trained(lookup, logbert, report)


# ---------------------------------------------------------------- the deployed file


def write_manifest(
    lookup: Lookup, baseline: Mapping[str, Any], out_dir: Path, traces_sha256: str
) -> dict[str, Any]:
    """``traces.json``: what the detector (5.4) needs to tell a normal trace."""
    from logad.tracking import git_commit

    manifest = {
        "model": DEPLOYED,
        "title": TITLES[DEPLOYED],
        "pattern_rule": PATTERN_RULE,
        "alert_rule": ALERT_RULE,
        "keys": lookup.keys,
        "patterns": [{"keys": list(p), "count": n} for p, n in lookup.patterns.items()],
        "baseline": {**baseline, "traces_sha256": traces_sha256},
        "git_commit": git_commit() or "unknown",
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    write_json(out_dir / MANIFEST, manifest)
    return manifest


def metrics_of(report: Mapping[str, Any]) -> dict[str, Any]:
    """The numbers DVC compares between runs (``task ml:metrics``)."""
    metrics: dict[str, Any] = {
        "patterns": report["patterns"],
        "held_out_alerts": {n: m["held_out_alerts"] for n, m in report["models"].items()},
        "probes": report["probes"],
        "logbert_threshold": report["logbert"]["threshold"],
    }
    if report["dev"] is not None:
        models = report["dev"]["models"]
        metrics["dev_faults"] = next(iter(models.values()))["faults"]
        metrics["dev_faults_caught"] = {n: m["faults_caught"] for n, m in models.items()}
        metrics["dev_alarms_outside_faults"] = {
            n: len(m["alarms_outside_faults"]) for n, m in models.items()
        }
    return metrics


def train_shop_traces(
    baseline_dir: Path,
    out_dir: Path,
    metrics_path: Path,
    settings: TraceSettings,
    *,
    dev_dir: Path | None = None,
    results_path: Path | None = None,
) -> dict[str, Any]:
    """Train both models on the baseline's traces, write the deployed lookup, the
    report, the metrics and (optionally) the results page."""
    traces = pl.read_parquet(baseline_dir / "traces.parquet")
    windows = pl.read_parquet(baseline_dir / "windows.parquet")
    dev, dev_faults = None, []
    if dev_dir is not None:
        dev = pl.read_parquet(dev_dir / "traces.parquet")
        summary = json.loads((dev_dir / "summary.json").read_text(encoding="utf-8"))
        dev_faults = summary.get("faults", [])
    trained = train_traces(traces, windows, settings, dev, dev_faults)
    digest = sha256(baseline_dir / "traces.parquet")
    write_manifest(trained.lookup, trained.report["baseline"], out_dir, digest)
    report = trained.report
    report["baseline"] = {
        **report["baseline"],
        "folder": baseline_dir.as_posix(),
        "traces_sha256": digest,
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


def results_markdown(report: Mapping[str, Any]) -> str:
    """docs/results/shop-traces.md, from the report (never edited by hand)."""
    base = report["baseline"]
    t = report["traces"]
    models = report["models"]
    lines = [
        "# The shop's trace model",
        "",
        "<!-- Written by `task ml:train-shop` from ml/data/models/shop_traces/report.json;"
        " do not edit by hand. -->",
        "",
        "Each request's trace as a **pattern**: its lines' keys, sorted (which lines it wrote"
        " and how many of each). The known-pattern lookup is deployed; LogBERT-lite is trained"
        " on the same patterns for comparison. Why: [ADR 0034](../adr/0034-shop-trace-model.md).",
        "",
        "## Training",
        "",
        f"- **Baseline:** {base['since']} to {base['until']}; held out from"
        f" {base['held_out_from']} (the window model's split).",
        f"- **Traces:** {t[TRAIN]:,} train, {t[CALIBRATE]:,} held-out normal, {t[UNUSUAL]}"
        f" unusual (an error line), {t[SKIPPED]} skipped (next to a gap or the period's ends).",
        f"- **Known patterns:** {report['patterns']}, made of {report['keys']} keys. The held-out"
        f" normal traces have {report['held_out_patterns']} patterns. In time order instead,"
        f" {report['held_out_new_orders']} of them would be a sequence never seen in training.",
        f"- **LogBERT-lite:** trained in {report['logbert']['fit_seconds']:.0f} s on the CPU;"
        f" alerts on a line never seen, or a surprise of {report['logbert']['threshold']:.2f}"
        " or more (just above every held-out normal trace).",
        "",
        "| Model | Held-out normal traces that alert |",
        "| --- | --- |",
    ]
    for name in MODELS:
        lines.append(f"| {TITLES[name]} | {models[name]['held_out_alerts']} of {t[CALIBRATE]:,} |")
    if report["unusual"]:
        lines += ["", "| Unusual trace | Errors | Lines | Known patterns | LogBERT-lite |"]
        lines += ["| --- | --- | --- | --- | --- |"]
        for u in report["unusual"]:
            verdict = {n: "alert" if u[n] else "no alert" for n in MODELS}
            lines.append(
                f"| {u['start']} | {u['errors']} | {len(u['keys'])} | {verdict['lookup']}"
                f" | {verdict['logbert']} |"
            )
    lines += [
        "",
        "## Made-up faults",
        "",
        "Held-out normal traces of 2 lines or more, changed on purpose. The share that alert:",
        "",
        "| Change | Known patterns | LogBERT-lite |",
        "| --- | --- | --- |",
    ]
    for probe, shares in report["probes"].items():
        lines.append(f"| {PROBES[probe]} | {shares['lookup']:.0%} | {shares['logbert']:.0%} |")
    dev = report["dev"]
    if dev is not None:
        lines += [
            "",
            "## Real faults (the dev set)",
            "",
            f"The chaos checks of {dev['since'][:10]}, {dev['since'][11:16]} to"
            f" {dev['until'][11:16]} UTC: {dev['traces']:,} traces, of which"
            f" {dev['quiet_traces']:,} overlap no fault. A fault is caught when a trace labelled"
            " with it alerts. Faults with no labelled trace are not listed.",
            "",
            "| Fault | Scenario | Status | Traces | Alerting, known patterns"
            " | Alerting, LogBERT-lite |",
            "| --- | --- | --- | --- | --- | --- |",
        ]
        for f in dev["faults"]:
            cells = [str(f[n]) if f[n] else "**missed**" for n in MODELS]
            lines.append(
                f"| {f['id']} | {f['scenario']} | {f['status']} | {f['traces']}"
                f" | {cells[0]} | {cells[1]} |"
            )
        lines += ["", "| Model | Faults caught | Alarms outside faults |", "| --- | --- | --- |"]
        for name in MODELS:
            m = dev["models"][name]
            alarms = m["alarms_outside_faults"]
            where = ", ".join(a["start"][11:19] for a in alarms[:5])
            more = f" and {len(alarms) - 5} more" if len(alarms) > 5 else ""
            lines.append(
                f"| {TITLES[name]} | {m['faults_caught']} of {m['faults']}"
                f" | {len(alarms)}{f' ({where}{more})' if where else ''} |"
            )
        flagged = [f for f in dev["faults"] if f[DEPLOYED]]
        if flagged:
            lines += [
                "",
                "Lines never seen in training in each fault's alerting traces (known patterns;"
                " the most common first). They show what each alert came from:",
                "",
            ]
            for f in flagged:
                seen = (
                    ", ".join(f"`{k}`" for k in f["new_lines"]) or "none (known lines, a new mix)"
                )
                lines.append(f"- **Fault {f['id']}** ({f['scenario']}): {seen}")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- the registry

REGISTERED_MODEL = "shop_traces"
DESCRIPTION = (
    "The demo shop's trace model (ADR 0034): traces.json holds the known patterns of"
    " normal traces (a trace's keys, sorted). Alert when a trace's pattern is not one of"
    " them. Use models:/shop_traces@champion."
)


def version_tags(model_dir: Path) -> dict[str, str]:
    """What a service, or a person, needs to know about a version."""
    manifest = json.loads((model_dir / MANIFEST).read_text(encoding="utf-8"))
    base = manifest["baseline"]
    tags = {
        "model": manifest["model"],
        "title": manifest["title"],
        "format": "json",
        "sha256": sha256(model_dir / MANIFEST),
        "dataset": "shop baseline",
        "baseline": f"{base['since']} to {base['until']}",
        "baseline_traces_sha256": base["traces_sha256"],
        "alert_rule": manifest["alert_rule"],
        "patterns": str(len(manifest["patterns"])),
        "git_commit": manifest["git_commit"],
    }
    report_path = model_dir / REPORT
    if report_path.is_file():
        dev = json.loads(report_path.read_text(encoding="utf-8")).get("dev")
        if dev is not None:
            mine = dev["models"][manifest["model"]]
            tags["dev_faults_caught"] = f"{mine['faults_caught']}/{mine['faults']}"
    return tags


def register(model_dir: Path, *, uri: str) -> int:
    """Register the folder as a version and point `champion` at it (``shop_registry``)."""
    tags = version_tags(model_dir)
    return register_folder(
        model_dir,
        name=REGISTERED_MODEL,
        description=DESCRIPTION,
        tags=tags,
        version_description=f"{tags['patterns']} known patterns; baseline {tags['baseline']}.",
        uri=uri,
    )


@dataclass(frozen=True)
class FetchedTraces:
    """A registered version, downloaded and checked."""

    version: int
    tags: dict[str, str]
    manifest: dict[str, Any]

    @property
    def lookup(self) -> Lookup:
        return Lookup({tuple(p["keys"]): int(p["count"]) for p in self.manifest["patterns"]})

    def alerts(self, traces: pl.DataFrame) -> Alerts:
        """Alerts for `traces` (``traces.parquet`` rows), as the detector will raise them."""
        return self.lookup.alerts(with_patterns(traces))


def fetch(alias: str, dest: Path, *, uri: str) -> FetchedTraces:
    """Download the version an alias points at, and check it against its tags."""
    version, tags, folder = download(REGISTERED_MODEL, alias, dest, uri=uri)
    if sha256(folder / MANIFEST) != tags["sha256"]:
        raise ValueError(f"{folder / MANIFEST}: does not match version {version}")
    manifest = json.loads((folder / MANIFEST).read_text(encoding="utf-8"))
    return FetchedTraces(version, tags, manifest)
