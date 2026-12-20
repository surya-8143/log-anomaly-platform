"""Tests for the shop's trace model (ADR 0034): patterns, which traces train, the lookup,
LogBERT-lite as its comparison, probes, the dev set, the stage and the registry.

Traces and windows are small and made up, in the shape `logad export` writes.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl
import pytest

from logad import shop_traces as st
from logad.cli import main
from logad.files import sha256
from logad.schemas import SHOP_TIME
from logad.shop_registry import CHAMPION

T0 = datetime(2026, 12, 16, 14, 0, tzinfo=UTC)
MINUTE = timedelta(minutes=1)
SF, ORDERS = "shop-storefront", "shop-orders"
BROWSE = [f"{SF} | info | request completed | GET /products 200"]
CART = [f"{SF} | info | item added to cart", f"{SF} | info | request completed | POST /cart 200"]
CHECKOUT = [
    f"{SF} | info | checkout started",
    f"{ORDERS} | info | order created",
    f"{ORDERS} | info | request completed | POST /orders 201",
    f"{SF} | info | request completed | POST /checkout 201",
]
BROKEN = f"{ORDERS} | error | request completed | POST /orders 503"
#: Tiny LogBERT-lite settings, so a test trains in seconds.
TINY = {"d_model": 16, "heads": 2, "layers": 1, "ff_dim": 32, "max_len": 16}
TINY_RUN = {**TINY, "epochs": 2, "samples_per_epoch": 512, "batch_size": 64}

TRACE_COLUMNS: dict[str, Any] = {
    "trace_id": pl.String,
    "start": SHOP_TIME,
    "end": SHOP_TIME,
    "services": pl.List(pl.String),
    "keys": pl.List(pl.String),
    "length": pl.UInt32,
    "errors": pl.UInt32,
    "fault_id": pl.Int64,
}
WINDOW_COLUMNS: dict[str, Any] = {
    "service": pl.String,
    "start": SHOP_TIME,
    "end": SHOP_TIME,
    "errors": pl.UInt32,
    "fault_id": pl.Int64,
}


def trace(
    minute: int, keys: Sequence[str], *, second: int = 10, fault_id: int | None = None
) -> dict[str, Any]:
    start = T0 + minute * MINUTE + timedelta(seconds=second)
    return {
        "trace_id": f"{minute:04d}{second:02d}{len(keys):02d}" + "0" * 24,
        "start": start,
        "end": start + timedelta(milliseconds=20),
        "services": sorted({k.split(" | ")[0] for k in keys}),
        "keys": list(keys),
        "length": len(keys),
        "errors": sum(" | error | " in k for k in keys),
        "fault_id": fault_id,
    }


def traces_frame(rows: Sequence[dict[str, Any]]) -> pl.DataFrame:
    return pl.DataFrame(rows, schema=TRACE_COLUMNS)


def windows_for(minutes: Sequence[int]) -> pl.DataFrame:
    """The windows the roles need: every service at each minute."""
    rows = [
        {
            "service": s,
            "start": T0 + m * MINUTE,
            "end": T0 + (m + 1) * MINUTE,
            "errors": 0,
            "fault_id": None,
        }
        for m in minutes
        for s in (ORDERS, SF)
    ]
    return pl.DataFrame(rows, schema=WINDOW_COLUMNS)


def normal(minutes: range, seed: int = 0) -> list[dict[str, Any]]:
    """Each minute: a few page views, a cart change and a checkout, the lines of the
    last two in a random order (as same-millisecond lines come out)."""
    rng = np.random.default_rng(seed)
    rows = []
    for minute in minutes:
        for second in range(1, 1 + int(rng.integers(2, 5))):
            rows.append(trace(minute, BROWSE, second=second))
        rows.append(trace(minute, list(rng.permutation(CART)), second=20))
        rows.append(trace(minute, list(rng.permutation(CHECKOUT)), second=30))
    return rows


# ---------------------------------------------------------------- settings and patterns


def test_settings_reject_unknown_keys_and_fill_in_logbert_defaults() -> None:
    assert st.TraceSettings.from_mapping(None) == st.TraceSettings()
    merged = st.TraceSettings.from_mapping({"logbert": {"epochs": 3}})
    assert merged.logbert == {**st.LOGBERT, "epochs": 3}
    with pytest.raises(ValueError, match="unknown shop_traces settings"):
        st.TraceSettings.from_mapping({"lookup": {}})
    with pytest.raises(ValueError, match="train_share"):
        st.TraceSettings(train_share=0.0)


def test_a_pattern_is_the_keys_sorted_so_order_does_not_count_but_repeats_do() -> None:
    frame = st.with_patterns(
        traces_frame(
            [trace(0, CART), trace(0, CART[::-1], second=20), trace(0, CART * 2, second=40)]
        )
    )
    lookup = st.Lookup.fit(frame.head(1))

    assert frame.get_column("pattern").to_list()[0] == sorted(CART)
    assert lookup.alerts(frame).tolist() == [False, False, True]  # the same lines; twice as many
    assert lookup.keys == sorted(CART)
    assert lookup.alerts_on([[*sorted(CART)[:1], BROKEN]]).tolist() == [True]


def test_patterns_are_counted_most_common_first_then_by_keys() -> None:
    frame = st.with_patterns(
        traces_frame(
            [
                trace(0, BROWSE),
                trace(0, CART, second=20),
                trace(1, CART),
                trace(1, [BROKEN], second=20),
            ]
        )
    )

    counted = st.counted(frame)

    assert counted.get_column("n").to_list() == [2, 1, 1]
    assert counted.get_column("pattern").to_list()[1:] == [[BROKEN], BROWSE]  # by their text


def test_each_pattern_is_scored_once() -> None:
    frame = st.with_patterns(traces_frame([trace(m, CART) for m in range(5)] + [trace(9, BROWSE)]))
    calls: list[int] = []

    def score(patterns: list[list[str]]) -> np.ndarray:
        calls.append(len(patterns))
        return np.array([len(p) for p in patterns])

    assert st.per_trace(frame, score).tolist() == [2, 2, 2, 2, 2, 1]
    assert calls == [2]


# ---------------------------------------------------------------- which traces do what


def test_roles_split_like_the_window_model_and_set_apart_errors_edges_and_faults() -> None:
    minutes = [m for m in range(12) if m != 6]  # nothing ran at 6
    windows = windows_for(minutes)
    traces = traces_frame(
        [
            trace(0, BROWSE),  # the period's first minute: maybe cut short
            trace(2, BROWSE),
            trace(3, [*CHECKOUT[:2], BROKEN]),  # an error while training
            trace(4, BROWSE, fault_id=3),
            trace(5, BROWSE),  # next to the gap
            trace(8, BROWSE),
            trace(9, [*CHECKOUT[:2], BROKEN]),
            trace(11, BROWSE),  # the period's last minute
        ]
    )

    with_roles, cut = st.roles(traces, windows, train_share=0.5)

    assert cut == T0 + 5 * MINUTE  # 11 minutes: the first 5 train
    assert with_roles.get_column("role").to_list() == [
        st.SKIPPED,
        st.TRAIN,
        st.UNUSUAL,
        st.SKIPPED,
        st.SKIPPED,
        st.CALIBRATE,
        st.UNUSUAL,
        st.SKIPPED,
    ]


def test_a_trace_ending_in_a_minute_next_to_a_gap_is_skipped() -> None:
    windows = windows_for([0, 1, 2, 3, 5, 6])
    long = {**trace(2, BROWSE, second=59), "end": T0 + 3 * MINUTE + timedelta(seconds=1)}

    with_roles, _ = st.roles(traces_frame([trace(2, BROWSE), long]), windows, 0.9)

    assert with_roles.get_column("role").to_list() == [st.TRAIN, st.SKIPPED]


# ---------------------------------------------------------------- probes and the dev set


def test_each_probe_changes_the_middle_of_the_trace() -> None:
    keys = ["a", "b", "c", "d"]

    assert st.probed(keys, "dropped") == ["a", "b", "d"]
    assert st.probed(keys, "twice") == ["a", "b", "c", "c", "d"]
    assert st.probed(keys, "unseen") == ["a", "b", st.PROBE_KEY, "d"]
    assert st.probed(keys, "cut_short") == ["a", "b"]
    assert st.probed(["a", "b"], "dropped") == ["a"]
    assert set(st.PROBES) == {"dropped", "twice", "unseen", "cut_short"}
    with pytest.raises(ValueError, match="unknown probe"):
        st.probed(keys, "louder")


def test_a_fault_is_caught_when_any_trace_labelled_with_it_alerts() -> None:
    dev = st.with_patterns(
        traces_frame(
            [
                trace(0, BROWSE, fault_id=1),
                trace(0, [BROKEN], second=20, fault_id=1),
                trace(1, BROWSE, fault_id=2),
                trace(2, BROWSE),
                trace(3, [BROKEN]),
            ]
        )
    )
    alerts = st.Lookup.fit(st.with_patterns(traces_frame([trace(0, BROWSE)]))).alerts(dev)

    result = st.evaluate_dev(alerts, dev, "lookup")

    assert result.caught == {1: 1}
    assert result.missed == [2]
    assert result.faults == 2
    assert result.alarms_outside_faults == [
        ((T0 + 3 * MINUTE + timedelta(seconds=10)).isoformat(), [BROKEN])
    ]


def test_new_lines_are_the_unseen_keys_most_traces_wrote() -> None:
    rows = st.with_patterns(
        traces_frame(
            [
                trace(0, [*BROWSE, "b", "b"]),  # counted once for this trace
                trace(1, ["a", "b"]),
                trace(2, ["c", *CART]),
                trace(3, ["d"]),
            ]
        )
    )

    assert st.new_lines(rows, known={*BROWSE, *CART}) == ["b", "a", "c"]
    assert st.new_lines(rows.head(0), known=BROWSE) == []


# ---------------------------------------------------------------- the stage, end to end


def write_export(
    folder: Path, traces: pl.DataFrame, windows: pl.DataFrame, faults: list[Any]
) -> Path:
    folder.mkdir(parents=True)
    traces.write_parquet(folder / "traces.parquet")
    windows.write_parquet(folder / "windows.parquet")
    (folder / "summary.json").write_text(json.dumps({"faults": faults}), encoding="utf-8")
    return folder


@pytest.fixture(scope="module")
def exports(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    """80 normal minutes, and a dev set: fault 1 adds a failed order, fault 2 is only normal
    traces, and a quiet minute has a failed order too."""
    root = tmp_path_factory.mktemp("shop-traces")
    baseline = traces_frame(normal(range(80)))
    dev_rows = [
        *normal(range(1000, 1001), seed=1),
        trace(1000, [*CHECKOUT[:2], BROKEN], second=50, fault_id=1),
        *({**r, "fault_id": 2} for r in normal(range(1001, 1002), seed=2)),
        *normal(range(1002, 1003), seed=3),
        trace(1002, [BROKEN], second=55),
    ]
    faults = [
        {"id": 1, "scenario": "db_outage", "status": "ended"},
        {"id": 2, "scenario": "slow_payments", "status": "stopped"},
    ]
    return {
        "baseline": write_export(root / "baseline", baseline, windows_for(range(80)), []),
        "dev": write_export(
            root / "dev", traces_frame(dev_rows), windows_for(range(1000, 1003)), faults
        ),
        "root": root,
    }


@pytest.fixture(scope="module")
def trained(exports: dict[str, Path]) -> dict[str, Any]:
    pytest.importorskip("torch")
    out = exports["root"] / "model"
    report = st.train_shop_traces(
        exports["baseline"],
        out,
        exports["root"] / "reports" / "traces.json",
        st.TraceSettings(logbert=TINY_RUN),
        dev_dir=exports["dev"],
        results_path=exports["root"] / "results" / "shop-traces.md",
    )
    return {"report": report, "out": out, "root": exports["root"]}


def test_the_stage_writes_the_known_patterns_for_the_detector(trained: dict[str, Any]) -> None:
    manifest = json.loads((trained["out"] / st.MANIFEST).read_text(encoding="utf-8"))

    patterns = {tuple(p["keys"]): p["count"] for p in manifest["patterns"]}
    assert manifest["model"] == "lookup"
    assert manifest["alert_rule"] == st.ALERT_RULE
    assert set(patterns) == {tuple(BROWSE), tuple(sorted(CART)), tuple(sorted(CHECKOUT))}
    assert sum(patterns.values()) == trained["report"]["traces"]["train"]
    assert manifest["keys"] == sorted({*BROWSE, *CART, *CHECKOUT})
    assert manifest["baseline"]["traces_sha256"] == trained["report"]["baseline"]["traces_sha256"]


def test_the_report_counts_traces_held_out_alerts_probes_and_the_dev_set(
    trained: dict[str, Any],
) -> None:
    report = trained["report"]
    lookup = report["dev"]["models"]["lookup"]

    assert report["traces"]["train"] + report["traces"]["calibrate"] + report["traces"][
        "skipped"
    ] == len(normal(range(80)))
    assert report["traces"]["unusual"] == 0
    assert report["patterns"] == 3
    assert report["held_out_patterns"] == 3
    assert report["held_out_new_orders"] > 0  # 24 orders of a checkout's lines: some are new
    assert report["models"]["lookup"]["held_out_alerts"] == 0
    assert report["models"]["logbert"]["held_out_alerts"] == 0  # its threshold is above them
    assert all(share == 1.0 for share in (p["lookup"] for p in report["probes"].values()))
    assert all(0 <= p["logbert"] <= 1 for p in report["probes"].values())
    assert lookup["faults_caught"] == 1
    assert lookup["faults"] == 2
    assert [a["keys"] for a in lookup["alarms_outside_faults"]] == [[BROKEN]]
    first, second = report["dev"]["faults"]
    assert first == {**first, "id": 1, "scenario": "db_outage", "lookup": 1, "new_lines": [BROKEN]}
    assert second == {**second, "id": 2, "status": "stopped", "lookup": 0, "new_lines": []}
    assert report["dev"]["models"]["logbert"]["faults_caught"] >= 1  # a line never seen


def test_the_metrics_and_results_page_come_from_the_report(trained: dict[str, Any]) -> None:
    metrics = json.loads((trained["root"] / "reports" / "traces.json").read_text(encoding="utf-8"))
    page = (trained["root"] / "results" / "shop-traces.md").read_text(encoding="utf-8")

    assert metrics["patterns"] == 3
    assert metrics["held_out_alerts"]["lookup"] == 0
    assert metrics["dev_faults_caught"]["lookup"] == 1
    assert metrics["dev_alarms_outside_faults"]["lookup"] == 1
    assert "do not edit by hand" in page
    assert "| one line missing | 100% |" in page
    assert "| 1 | db_outage | ended |" in page
    assert "| Known patterns | 1 of 2 | 1 (06:42:55) |" in page
    assert f"- **Fault 1** (db_outage): `{BROKEN}`" in page
    assert "**Fault 2**" not in page  # nothing of it alerted
    assert page == st.results_markdown(trained["report"])


def test_an_error_trace_is_reported_and_never_trains(tmp_path: Path) -> None:
    pytest.importorskip("torch")
    rows = normal(range(40))
    rows.append(trace(35, [*CHECKOUT[:2], BROKEN], second=50))  # held out, with an error
    rows.append(trace(5, [*CHECKOUT[:2], BROKEN], second=50))  # in training, with an error
    baseline = write_export(tmp_path / "baseline", traces_frame(rows), windows_for(range(40)), [])

    report = st.train_shop_traces(
        baseline, tmp_path / "model", tmp_path / "m.json", st.TraceSettings(logbert=TINY_RUN)
    )

    assert report["traces"]["unusual"] == 2
    assert all(u["lookup"] for u in report["unusual"])  # its pattern was never trained on
    assert report["patterns"] == 3
    assert report["dev"] is None
    assert "Real faults" not in st.results_markdown(report)


# ---------------------------------------------------------------- the registry


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    """A local MLflow store in a temp folder (MLflow 3 refuses one unless allowed)."""
    monkeypatch.setenv("MLFLOW_ALLOW_FILE_STORE", "true")
    monkeypatch.setenv("MLFLOW_DISABLE_TELEMETRY", "true")
    return (tmp_path / "mlruns").as_uri()


def test_registering_and_fetching_give_the_same_alerts(
    trained: dict[str, Any], store: str, tmp_path: Path, exports: dict[str, Path]
) -> None:
    assert st.register(trained["out"], uri=store) == 1
    assert st.register(trained["out"], uri=store) == 1  # the same files: the same version

    got = st.fetch(CHAMPION, tmp_path / "dl", uri=store)

    dev = pl.read_parquet(exports["dev"] / "traces.parquet")
    assert got.version == 1
    assert got.tags["patterns"] == "3"
    assert got.tags["dev_faults_caught"] == "1/2"
    assert got.tags["sha256"] == sha256(trained["out"] / st.MANIFEST)
    assert got.alerts(dev).tolist() == dev.get_column("keys").list.contains(BROKEN).to_list()


def test_a_changed_manifest_is_refused(trained: dict[str, Any], store: str, tmp_path: Path) -> None:
    st.register(trained["out"], uri=store)
    (stored,) = (tmp_path / "mlruns").rglob(f"model/{st.MANIFEST}")
    stored.write_text(
        stored.read_text(encoding="utf-8").replace('"count": ', '"count": 1'), encoding="utf-8"
    )

    with pytest.raises(ValueError, match="does not match version 1"):
        st.fetch(CHAMPION, tmp_path / "dl", uri=store)


# ---------------------------------------------------------------- the commands


def test_training_needs_the_baseline_export(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["train-shop-traces", f"--baseline={tmp_path / 'none'}"]) == 1
    assert "export the baseline first" in capsys.readouterr().out


def test_the_commands_train_without_a_dev_set_and_register(
    exports: dict[str, Path],
    tmp_path: Path,
    store: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    pytest.importorskip("torch")
    params = tmp_path / "params.yaml"
    params.write_text(json.dumps({"shop_traces": {"logbert": TINY_RUN}}), encoding="utf-8")
    out = tmp_path / "model"
    args = [
        "train-shop-traces",
        f"--baseline={exports['baseline']}",
        f"--dev={tmp_path / 'no-dev'}",
        f"--out-dir={out}",
        f"--metrics={tmp_path / 'metrics.json'}",
        f"--results={tmp_path / 'page.md'}",
        f"--params={params}",
    ]
    assert main(args) == 0
    monkeypatch.setenv("MLFLOW_TRACKING_URI", store)
    assert main(["register-shop-traces", f"--model-dir={out}"]) == 0

    printed = capsys.readouterr().out
    assert "training without the dev set" in printed
    assert "3 known patterns" in printed
    assert "Known patterns   0 of" in printed
    assert "held-out traces alert" in printed
    assert "shop_traces version 1 is now champion" in printed


def test_registering_needs_a_tracking_server(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MLFLOW_TRACKING_URI", raising=False)

    assert main(["register-shop-traces"]) == 1
