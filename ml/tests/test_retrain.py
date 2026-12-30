"""Tests for the retraining (logad.retrain, logad retrain, ADR 0105), on made-up traffic: which
minutes train and which are the exam's, which challengers win, and what MLflow gets.

How an exam is marked is test_gate.py's."""

from __future__ import annotations

import importlib.metadata
import json
import os
import subprocess
import sys
import tomllib
from collections.abc import Iterator, Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl
import psycopg
import pytest
from packaging.markers import Marker

from chaos_controller.cli import migrate as migrate_chaos
from correlator.cli import migrate as migrate_correlator
from detector.cli import migrate as migrate_detector
from detector.models import Models
from detector.store import Store as DetectorStore
from detector.training import TrainingMinute, TrainingTraces, TrainingWindow
from ingestor_testing import database_container
from logad import cli, retrain, shop_traces, shop_windows
from logad.retrain import (
    TRACES,
    WINDOWS,
    NoChampionError,
    Outcome,
    RetrainSettings,
    Split,
    compete,
    record,
    register,
    split,
)
from logad.shop import Period, conninfo, faults_frame
from logad.shop_traces import FetchedTraces, TraceSettings
from logad.shop_windows import FetchedWindows, WindowSettings
from logad.training_data import (
    INCIDENT_COLUMNS,
    TRACE_COLUMNS,
    WINDOW_COLUMNS,
    Kept,
    NotEnoughDataError,
    build_training,
)

T0 = datetime(2026, 12, 29, 10, 0, tzinfo=UTC)
MINUTE = timedelta(minutes=1)
SF, ORDERS = "shop-storefront", "shop-orders"
PAGE, CREATED = f"{SF} | info | request completed | GET / 200", f"{ORDERS} | info | order created"
FAILED = f"{ORDERS} | error | database error"
POINTS = f"{ORDERS} | info | points added"

LENGTH = 400  # minutes of made-up traffic
FAULTS = (60, 100, 340)  # minutes in which the database was down, for 90 seconds
SETTINGS = RetrainSettings(
    least_training_hours=1, least_ordinary_hours=0.5, least_faults=2, quiet_before_s=300
)


def traffic(
    minutes: Sequence[int],
    *,
    down: Sequence[int] = (),
    busy: float = 1.0,
    points: bool = False,
    seed: int = 0,
) -> tuple[pl.DataFrame, pl.DataFrame]:
    """The shop's minutes: pages, and orders that fail while the database is `down` (minutes).
    `busy` multiplies how much the orders vary; with `points` each writes one more line."""
    rng = np.random.default_rng(seed)
    windows, traces = [], []
    for n in minutes:
        start = T0 + n * MINUTE
        pages, orders = 20 + int(rng.integers(0, 6)), 5 + int(rng.integers(0, 1 + int(3 * busy)))
        failed = orders if n in down else 0
        wrote = {CREATED: orders - failed, FAILED: failed, POINTS: orders if points else 0}
        for service, keys in ((SF, {PAGE: pages}), (ORDERS, wrote)):
            some = {key: count for key, count in sorted(keys.items()) if count}
            p50 = 20.0 + float(rng.uniform(0, 4)) if service == SF else None
            windows.append((
                service, start, start + MINUTE, list(some), list(some.values()),
                sum(some.values()), failed if service == ORDERS else 0, 0,
                pages if service == SF else 0, 0, p50, p50 and p50 * 2, p50 and p50 * 3,
            ))  # fmt: skip
        extra = [POINTS] if points else []
        traces.append((start, [PAGE], pages, 0))
        if orders - failed:
            traces.append((start, sorted([PAGE, CREATED, *extra]), orders - failed, 0))
        if failed:
            traces.append((start, sorted([PAGE, FAILED, *extra]), failed, failed))
    return (
        pl.DataFrame(windows, schema=WINDOW_COLUMNS, orient="row"),
        pl.DataFrame(traces, schema=TRACE_COLUMNS, orient="row"),
    )


def kept(
    tables: tuple[pl.DataFrame, pl.DataFrame],
    faults: Sequence[int] = FAULTS,
    incidents: Sequence[tuple[int, int, str]] = (),
    status: str = "ended",
) -> Kept:
    windows, traces = tables
    until = windows["end"].max()
    assert isinstance(until, datetime)
    rows = [
        (n, "db_outage", status, None, T0 + n * MINUTE, T0 + (n + 1.5) * MINUTE) for n in faults
    ]
    return Kept(
        Period(windows["start"].min(), until, 60),  # type: ignore[arg-type]
        windows,
        traces,
        faults_frame(rows, until, 60),
        pl.DataFrame(
            [(str(a), T0 + a * MINUTE, T0 + b * MINUTE, severity) for a, b, severity in incidents],
            schema=INCIDENT_COLUMNS,
            orient="row",
        ),
    )


def down(faults: Sequence[int] = FAULTS) -> list[int]:
    return [n + more for n in faults for more in (0, 1)]


def planned(data: Kept, settings: RetrainSettings = SETTINGS, **options: bool) -> Split:
    return split(data, build_training(data, **options), settings)


def numbers(starts: Any) -> list[int]:
    return sorted({(start - T0) // MINUTE for start in starts})


@pytest.fixture(scope="module")
def usual() -> Split:
    return planned(kept(traffic(range(LENGTH), down=down())))


# ---------------------------------------------------------------- which minutes do what


def test_the_exam_is_never_trained_on(usual: Split) -> None:
    """The newest quarter, and the faults with 5 minutes before them and 1 after."""
    around = [*range(55, 63), *range(95, 103), *range(335, 343)]
    assert numbers(usual.questions.around) == around
    # 342 still meets the fault's span, which ends 1 minute after the fault.
    assert numbers(usual.questions.ordinary) == [
        n for n in range(300, 400) if n not in (340, 341, 342)
    ]
    assert usual.questions.asked == set(FAULTS)
    for trained in (usual.windows, usual.traces):
        minutes = numbers(trained.filter("normal")["start"])
        assert minutes == [n for n in range(300) if n not in around]
    for examined in (usual.exam_windows, usual.exam_traces):
        assert numbers(examined["start"]) == sorted({*around, *range(300, 400)})


def test_minutes_of_the_exam_leave_no_gap_in_the_training(usual: Split) -> None:
    """A gap would leave out its neighbours too, as minutes that were cut short."""
    assert numbers(usual.windows["start"]) == list(range(300))
    rows, _ = shop_windows.roles(usual.windows, 0.75)
    skipped = numbers(rows.filter(pl.col("role") == shop_windows.SKIPPED)["start"])
    assert skipped == [*range(55, 63), *range(95, 103)]


def test_a_minute_that_was_cut_short_is_no_ordinary_traffic() -> None:
    minutes = [n for n in range(LENGTH) if not 350 <= n < 360]
    data = planned(kept(traffic(minutes, down=down())))
    left_out = {n for n in range(300, 400) if n not in numbers(data.questions.ordinary)}
    assert left_out == {340, 341, 342, 349, *range(350, 360), 360}


def test_only_faults_that_ran_to_their_end_while_the_detector_watched_are_asked() -> None:
    # Of the faults 100 and 340 a minute is missing. The one at 60 was over in minute 61.
    tables = traffic([n for n in range(LENGTH) if n not in (62, 101, 340)], down=down())
    data = planned(kept(tables, faults=(20, 60, 100, 340)))
    assert data.questions.asked == {20, 60}
    assert {span.id for span in data.questions.spans} == {20, 60, 100, 340}  # but known

    with pytest.raises(NotEnoughDataError, match=r"^0 faults of chaos .* 2 are needed"):
        planned(kept(tables, status="aborted"))


def test_the_last_faults_are_asked() -> None:
    every = tuple(range(20, 280, 20))
    data = planned(kept(traffic(range(LENGTH), down=down(every)), faults=every),
                   replace(SETTINGS, most_faults=3))  # fmt: skip
    assert data.questions.asked == {220, 240, 260}
    # The others are never trained on either, as no fault is.
    assert not {20, 21, 22} & set(numbers(data.windows.filter("normal")["start"]))


@pytest.mark.parametrize(
    ("settings", "why"),
    [
        ({"least_faults": 4}, "3 faults of chaos to try the models on, and 4 are needed"),
        ({"least_training_hours": 5.0}, r"4\.7 hours of normal traffic to train on, and 5 are"),
        ({"least_ordinary_hours": 2.0}, r"1\.6 hours of ordinary traffic .* and 2 are needed"),
    ],
)
def test_too_little_data_says_what_is_missing(settings: dict[str, Any], why: str) -> None:
    data = kept(traffic(range(LENGTH), down=down()))
    with pytest.raises(NotEnoughDataError, match=why):
        planned(data, replace(SETTINGS, **settings))


def test_just_enough_data_is_enough() -> None:
    """Also of ordinary traffic, for which a very small share still leaves the last minute."""
    data = kept(traffic(range(LENGTH), down=down()))
    normal = LENGTH - 100 - 2 * 8  # without the newest quarter, and two faults with their minutes
    split = planned(data, replace(SETTINGS, least_training_hours=normal / 60))
    assert split.windows.filter("normal").get_column("start").n_unique() == normal
    last = planned(data, replace(SETTINGS, test_share=1e-20, least_ordinary_hours=1 / 60))
    assert numbers(last.questions.ordinary) == [LENGTH - 1]


def test_only_normal_minutes_count_as_training() -> None:
    data = kept(traffic(range(LENGTH), down=down()), incidents=[(110, 300, "major")])
    with pytest.raises(NotEnoughDataError, match=r"^1\.6 hours of normal traffic to train on"):
        planned(data, replace(SETTINGS, least_training_hours=1.7))


def test_a_service_seen_for_too_short_a_time_is_not_trained(tmp_path: Path) -> None:
    windows, traces = traffic(range(LENGTH), down=down())
    young = windows.filter((pl.col("service") == SF) & (pl.col("start") >= T0 + 290 * MINUTE))
    more = pl.concat([windows, young.with_columns(service=pl.lit("shop-new"))])
    data = planned(kept((more, traces)))
    with pytest.raises(NotEnoughDataError, match="shop-new has no normal minutes to train on"):
        retrain.train_windows(data, WindowSettings(), tmp_path, "")


def test_settings_reject_unknown_keys_and_bad_values() -> None:
    assert RetrainSettings.from_mapping(None) == RetrainSettings()
    assert RetrainSettings.from_mapping({"least_faults": 3}).least_faults == 3
    with pytest.raises(ValueError, match="unknown retraining settings"):
        RetrainSettings.from_mapping({"least_fault": 3})
    bad: list[tuple[dict[str, Any], str]] = [
        ({"test_share": 0.0}, "test_share"),
        ({"test_share": 1.0}, "test_share"),
        ({"least_faults": 0}, "least_faults"),
        ({"least_faults": 5, "most_faults": 4}, "least_faults"),
        ({"least_training_hours": -1}, "least hours"),
        ({"quiet_before_s": -1}, "quiet_before_s"),
        ({"verdict_budget_ms": 0}, "verdict_budget_ms"),
        ({"shadow_hours": 0}, "the trial's settings"),
        ({"shadow_verdict_ms": 0}, "the trial's settings"),
    ]
    for values, what in bad:
        with pytest.raises(ValueError, match=what):
            RetrainSettings(**values)


def test_the_settings_in_params_yaml_are_the_defaults() -> None:
    from logad.params import load_params

    params = load_params(Path(__file__).parents[1] / "params.yaml")
    assert RetrainSettings.from_mapping(params["retraining"]) == RetrainSettings()


# ---------------------------------------------------------------- who wins


def models_of(folder: Path) -> tuple[FetchedWindows, FetchedTraces]:
    windows, traces = folder / WINDOWS, folder / TRACES
    return (
        FetchedWindows(7, {}, windows, json.loads((windows / "windows.json").read_text("utf-8"))),
        FetchedTraces(3, {}, json.loads((traces / "traces.json").read_text("utf-8"))),
    )


@pytest.fixture(scope="module")
def champions(
    usual: Split, tmp_path_factory: pytest.TempPathFactory
) -> tuple[FetchedWindows, FetchedTraces]:
    pytest.importorskip("onnx")
    folder = tmp_path_factory.mktemp("champions")
    retrain.train_windows(usual, WindowSettings(), folder / WINDOWS, "")
    retrain.train_traces(usual, TraceSettings(), folder / TRACES, "")
    return models_of(folder)


def outcomes(
    data: Split, champions: tuple[FetchedWindows, FetchedTraces], folder: Path
) -> dict[str, Outcome]:
    found = compete(data, champions, folder, SETTINGS, WindowSettings(), TraceSettings())
    return {outcome.model: outcome for outcome in found}


def test_a_model_that_learned_the_same_is_no_better(
    usual: Split, champions: tuple[FetchedWindows, FetchedTraces], tmp_path: Path
) -> None:
    for name, outcome in outcomes(usual, champions, tmp_path).items():
        assert not outcome.decision.passed
        assert outcome.decision.why.startswith("no better than the champion (F1 1.000"), name
        assert outcome.challenger.caught == FAULTS
        assert 0 < outcome.challenger.verdict_ms < SETTINGS.verdict_budget_ms


def test_a_model_that_learned_how_the_shop_is_now_wins(
    champions: tuple[FetchedWindows, FetchedTraces], tmp_path: Path
) -> None:
    """Every order writes one more line than when the champion was trained: it alerts in
    every minute, in a minor incident that does not end."""
    now = traffic(range(LENGTH), down=down(), points=True)
    data = planned(kept(now, incidents=[(0, LENGTH, "minor")]))

    for name, outcome in outcomes(data, champions, tmp_path).items():
        assert outcome.decision.passed, name
        assert outcome.champion.false_alarms_per_hour == 60.0
        assert outcome.challenger.false_alarms_per_hour < 2.0
        assert outcome.challenger.recall == 1.0
    learned = Models.load(tmp_path / TRACES, tmp_path / WINDOWS)  # the detector takes them
    assert POINTS in learned.traces.keys
    assert learned.windows.services[ORDERS].keys == (CREATED, POINTS)


def test_a_model_that_learned_from_an_outage_is_turned_down(
    champions: tuple[FetchedWindows, FetchedTraces], tmp_path: Path
) -> None:
    """The database was down now and then, and nothing says so: no fault, no incident."""
    often = [n for n in range(300) if n % 10 == 3]
    data = planned(kept(traffic(range(LENGTH), down=[*often, *down()])))

    found = outcomes(data, champions, tmp_path)

    windows = found[WINDOWS]
    assert not windows.decision.passed
    assert windows.decision.why.startswith("finds the faults less well")
    assert windows.challenger.recall < windows.champion.recall == 1.0
    # A request with an error line is never learned, however often it comes.
    assert found[TRACES].challenger.recall == 1.0


def test_minutes_of_a_serious_incident_are_not_learned(
    champions: tuple[FetchedWindows, FetchedTraces], tmp_path: Path
) -> None:
    """The same outages, once the correlator has seen them."""
    often = [n for n in range(300) if n % 10 == 3]
    seen = [(n, n + 1, "critical") for n in often]
    data = planned(kept(traffic(range(LENGTH), down=[*often, *down()]), incidents=seen))

    windows = outcomes(data, champions, tmp_path)[WINDOWS]

    assert windows.challenger.recall == 1.0
    manifest = json.loads((tmp_path / WINDOWS / "windows.json").read_text("utf-8"))
    assert f"key={FAILED}" not in manifest["services"][ORDERS]["features"]


def test_a_score_at_the_threshold_alerts_as_in_the_detector(
    usual: Split, champions: tuple[FetchedWindows, FetchedTraces]
) -> None:
    model = champions[0]
    own = usual.exam_windows.filter(pl.col("service") == SF)
    highest = float(model.score(SF, own).max())
    alerted = []
    for threshold in (highest, np.nextafter(highest, np.inf)):
        services = {SF: {**model.manifest["services"][SF], "threshold": threshold}}
        changed = replace(model, manifest={**model.manifest, "services": services})
        marked = retrain.examine_windows(changed, usual)
        alerted.append(bool(marked.false_alarms or marked.false_around or marked.caught))
    assert alerted == [True, False]


def test_the_time_of_a_verdict_is_in_milliseconds(
    usual: Split,
    champions: tuple[FetchedWindows, FetchedTraces],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(retrain, "time_calls", lambda call, calls: np.full(calls, 0.002))
    assert retrain.examine_windows(champions[0], usual).verdict_ms == pytest.approx(2.0)
    assert retrain.examine_traces(champions[1], usual).verdict_ms == pytest.approx(2.0)


def test_a_model_is_too_slow_for_a_budget_it_cannot_keep(
    usual: Split, champions: tuple[FetchedWindows, FetchedTraces], tmp_path: Path
) -> None:
    tight = replace(SETTINGS, verdict_budget_ms=1e-9)
    found = compete(usual, champions, tmp_path, tight, WindowSettings(), TraceSettings())
    assert all("too slow" in outcome.decision.why for outcome in found)


def test_the_trace_model_learns_the_held_out_minutes_too(tmp_path: Path) -> None:
    """It has no threshold to set, so none of its minutes need holding out."""
    windows, traces = traffic(range(LENGTH), down=down())
    rare = pl.DataFrame([(T0 + 280 * MINUTE, [PAGE, PAGE], 1, 0)], schema=TRACE_COLUMNS,
                        orient="row")  # fmt: skip
    data = planned(kept((windows, pl.concat([traces, rare]).sort("start"))))
    retrain.train_traces(data, TraceSettings(), tmp_path, "digest")
    manifest = json.loads((tmp_path / "traces.json").read_text("utf-8"))
    assert {"keys": [PAGE, PAGE], "count": 1} in manifest["patterns"]
    assert manifest["baseline"] == {
        "since": T0.isoformat(),
        "until": (T0 + 300 * MINUTE).isoformat(),
        "held_out_from": (T0 + 225 * MINUTE).isoformat(),
        "traces_sha256": "digest",
    }

    nothing = replace(data, traces=data.traces.with_columns(normal=pl.lit(False)))
    with pytest.raises(NotEnoughDataError, match="no normal request"):
        retrain.train_traces(nothing, TraceSettings(), tmp_path, "")


# ---------------------------------------------------------------- MLflow


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    """A local MLflow store in a temp folder (MLflow 3 refuses one unless allowed)."""
    monkeypatch.setenv("MLFLOW_ALLOW_FILE_STORE", "true")
    monkeypatch.setenv("MLFLOW_DISABLE_TELEMETRY", "true")
    return (tmp_path / "mlruns").as_uri()


def test_every_challenger_is_registered_but_only_a_winner_gets_the_alias(
    champions: tuple[FetchedWindows, FetchedTraces], store: str, tmp_path: Path
) -> None:
    from mlflow import MlflowClient

    client = MlflowClient(tracking_uri=store, registry_uri=store)
    assert shop_windows.register(champions[0].folder, uri=store) == 1
    fast = replace(champions[0], version=1), champions[1]
    now = kept(traffic(range(LENGTH), down=down(), points=True))
    won = outcomes(planned(now), fast, tmp_path / "won")[WINDOWS]
    again = kept(traffic(range(LENGTH), down=down(), seed=5))
    lost = outcomes(planned(again), fast, tmp_path / "lost")[WINDOWS]
    assert (won.decision.passed, lost.decision.passed) == (True, False)

    assert register(won, uri=store).version == 2
    assert register(lost, uri=store).version == 3

    aliases = client.get_registered_model(WINDOWS).aliases
    assert {name: int(version) for name, version in aliases.items()} == {
        "champion": 1,  # as it was: nothing is promoted here
        "challenger": 2,  # and stays, though a later one lost
    }
    first, second = (client.get_model_version(WINDOWS, str(n)).tags for n in (2, 3))
    assert (first["decision"], second["decision"]) == ("passed", "rejected")
    assert first["decision_why"] == won.decision.why
    assert first["dataset"] == "the detector's minutes"
    assert first["exam_f1"] == "1"
    assert float(first["champion_false_alarms_per_hour"]) == 60.0
    assert first["champion_version"] == "1"
    assert first["sha256"] != second["sha256"]
    fetched = shop_windows.fetch("challenger", tmp_path / "back", uri=store)
    assert fetched.version == 2


def test_without_a_champion_there_is_nothing_to_beat(store: str, tmp_path: Path) -> None:
    with pytest.raises(NoChampionError, match="task ml:register-shop"):
        retrain.fetch_champions(tmp_path, uri=store)


# ---------------------------------------------------------------- from platform-db to MLflow


def _minutes(tables: tuple[pl.DataFrame, pl.DataFrame]) -> list[TrainingMinute]:
    """The made-up traffic, as the detector's store takes it."""
    windows, traces = tables
    by_minute = traces.partition_by("start", as_dict=True, maintain_order=True)
    found = []
    for (start,), rows in windows.partition_by("start", as_dict=True, maintain_order=True).items():
        found.append(
            TrainingMinute(
                start,
                tuple(
                    TrainingWindow(
                        row["service"], row["start"], row["end"],
                        dict(zip(row["keys"], row["key_lines"], strict=True)),
                        *(row[name] for name in list(WINDOW_COLUMNS)[5:]),
                    )
                    for row in rows.iter_rows(named=True)
                ),
                tuple(
                    TrainingTraces(start, tuple(keys), n, errors)
                    for _, keys, n, errors in by_minute[(start,)].iter_rows()
                ),
            )
        )  # fmt: skip
    return found


@pytest.fixture(scope="module")
def platform_db(docker: None) -> Iterator[str]:
    """The shop with its new line in every order, as the platform's services stored it: the
    correlator has had a serious incident open ever since."""
    with database_container() as database:
        url = database.url
        for migrate in (migrate_chaos, migrate_detector, migrate_correlator):
            migrate(url)
        store = DetectorStore(url)
        try:
            store.save([], [], T0, _minutes(traffic(range(LENGTH), down=down(), points=True)))
        finally:
            store.close()
        with psycopg.connect(conninfo(url), autocommit=True) as connection:
            for n in FAULTS:
                connection.execute(
                    "INSERT INTO chaos.faults (scenario, target, params, duration_s, requested_at,"
                    " started_at, ended_at, status) VALUES ('db_outage', 'orders-db', '{}', 90,"
                    " %s, %s, %s, 'ended')",
                    (T0 + n * MINUTE, T0 + n * MINUTE, T0 + (n + 1.5) * MINUTE),
                )
            connection.execute(
                "INSERT INTO incidents.incidents (incident_id, status, severity, started_at,"
                " last_end_at, detected_at, opened_at, services, silent_services, error_services,"
                " windows, traces, unseen, sample_traces) VALUES ('change', 'open', 'major', %s,"
                " %s, %s, %s, '{shop-orders}', '{}', '{shop-orders}', 1, 0, '[]', '{}')",
                (T0, T0 + MINUTE, T0, T0),
            )
        yield url


PARAMS = """
retraining: {least_training_hours: 1, least_ordinary_hours: 0.5, least_faults: 2}
"""


def test_the_command_trains_on_what_was_kept_and_registers_the_winners(
    platform_db: str,
    champions: tuple[FetchedWindows, FetchedTraces],
    store: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from mlflow import MlflowClient

    monkeypatch.setenv("MLFLOW_TRACKING_URI", store)
    (tmp_path / "params.yaml").write_text(PARAMS, encoding="utf-8")
    work = tmp_path / "work"
    command = ["retrain", "--database-url", platform_db, "--work-dir", str(work)]
    command += ["--params", str(tmp_path / "params.yaml")]

    assert cli.main(command) == 0  # every minute is in the incident
    assert "not trained: 0.0 hours of normal traffic to train on" in capsys.readouterr().out
    command += ["--since", T0.isoformat(), "--incidents-are-normal"]

    assert cli.main(command) == 1
    assert "no champion to compare with" in capsys.readouterr().out
    shop_windows.register(champions[0].folder, uri=store)
    shop_traces.register(champions[0].folder.parent / TRACES, uri=store)
    (work / WINDOWS).mkdir(parents=True)
    (work / WINDOWS / "shop-gone.onnx").touch()  # an earlier run's

    assert cli.main([*command, "--dry-run"]) == 0
    assert f"{WINDOWS} passed: better than the champion" in capsys.readouterr().out
    client = MlflowClient(tracking_uri=store, registry_uri=store)
    assert client.get_registered_model(WINDOWS).aliases == {"champion": "1"}

    assert cli.main(command) == 0
    said = capsys.readouterr().out
    assert "trained on 4.5 hours of normal traffic; tried on 1.6 other hours and 3 faults" in said
    for name in (WINDOWS, TRACES):
        assert f"{name} version 2 passed: better than the champion" in said
        aliases = client.get_registered_model(name).aliases
        assert {alias: int(version) for alias, version in aliases.items()} == {
            "champion": 1,
            "challenger": 2,
        }
    assert sorted(path.name for path in (work / WINDOWS).iterdir()) == [
        f"{ORDERS}.onnx", f"{SF}.onnx", "windows.json",
    ]  # fmt: skip
    with psycopg.connect(conninfo(platform_db)) as connection:
        told = connection.execute(
            "SELECT model, kind, version, sha256, previous, detail FROM detector.model_events"
            " ORDER BY event_id"
        ).fetchall()
        history = connection.execute(
            "SELECT asked_by, status, detail, results FROM detector.retrainings ORDER BY run_id"
        ).fetchall()
    assert [run[1] for run in history] == ["nothing", "failed", "trained"]  # no dry run
    assert "no champion to compare with" in history[1][2]
    by, _, detail, results = history[2]
    assert by == "hand"
    assert detail.startswith("trained on 4.5 hours of normal traffic")
    assert detail in said
    assert results == [
        {"model": name, "version": 2, "champion_version": 1, "passed": True,
         "why": client.get_model_version(name, "2").tags["decision_why"]}
        for name in (WINDOWS, TRACES)
    ]  # fmt: skip
    assert told == [
        (name, "passed", 2, client.get_model_version(name, "2").tags["sha256"], None,
         client.get_model_version(name, "2").tags["decision_why"])
        for name in (WINDOWS, TRACES)
    ]  # fmt: skip
    report = json.loads((work / "report.json").read_text(encoding="utf-8"))
    assert report["models"][WINDOWS]["version"] == 2
    assert report["models"][WINDOWS]["champion_version"] == 1
    assert (report["training_minutes"], report["faults"]) == (272, [1, 2, 3])
    assert "platform-test" not in json.dumps(report)


ROOT = Path(__file__).resolve().parents[2]


def in_the_image() -> set[str]:
    """The packages that ml/Dockerfile installs, `logad[retraining]` and what that needs, by
    the lock file, for the machine that this runs on."""
    locked = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))["package"]
    packages: dict[str, dict[str, Any]] = {one["name"]: one for one in locked}
    found: set[tuple[str, str | None]] = set()
    waiting: list[tuple[str, str | None]] = [("logad", None), ("logad", "retraining")]
    while waiting:
        if (one := waiting.pop()) in found:
            continue
        found.add(one)
        name, extra = one
        package = packages[name]
        needs = package.get("optional-dependencies", {}).get(extra, []) if extra else (
            package.get("dependencies", []))  # fmt: skip
        for need in needs:
            if "marker" not in need or Marker(need["marker"]).evaluate({"extra": ""}):
                waiting += [
                    (need["name"], None),
                    *((need["name"], e) for e in need.get("extra", [])),
                ]
    return {name for name, _ in found}


# What is not in the image cannot be imported in this process.
AS_IN_THE_IMAGE = """
import json, sys
from importlib.machinery import PathFinder
absent = set(json.loads(sys.argv.pop(1)))

class Finder(PathFinder):
    @classmethod
    def find_spec(cls, name, path=None, target=None):
        return None if name.partition(".")[0] in absent else super().find_spec(name, path, target)

sys.meta_path[sys.meta_path.index(PathFinder)] = Finder
from logad.cli import main
sys.exit(main(sys.argv[1:]))
"""


def test_the_image_has_all_that_the_commands_need(
    platform_db: str,
    champions: tuple[FetchedWindows, FetchedTraces],
    store: str,
    tmp_path: Path,
) -> None:
    """Much is imported only when it is used, so a package that is missing would show on the
    first Sunday."""
    shop_windows.register(champions[0].folder, uri=store)
    shop_traces.register(champions[0].folder.parent / TRACES, uri=store)
    (tmp_path / "params.yaml").write_text(PARAMS, encoding="utf-8")
    there = {name.lower().replace("_", "-") for name in in_the_image()}
    assert {"onnx", "psycopg-binary", "mlflow-skinny"} <= there
    absent = [
        module
        for module, owners in importlib.metadata.packages_distributions().items()
        if not there & {owner.lower().replace("_", "-") for owner in owners}
    ]
    # Our own packages are only linked here, so Python does not list what is in them.
    ours = {path.parent.name for path in ROOT.glob("*/*/src/*/__init__.py")}
    absent += sorted(name for name in ours if name.replace("_", "-") not in there)
    assert {"torch", "matplotlib", "pyarrow", "detector", "pytest"} <= set(absent)

    def run(*command: str) -> str:
        done = subprocess.run(  # noqa: S603 (this Python, with arguments made here)
            [sys.executable, "-c", AS_IN_THE_IMAGE, json.dumps(absent), *command,
             "--params", str(tmp_path / "params.yaml"), "--database-url", platform_db],
            env={**os.environ, "MLFLOW_TRACKING_URI": store, "PYTHONUTF8": "1"},
            capture_output=True, encoding="utf-8", check=False,
        )  # fmt: skip
        assert done.returncode == 0, done.stdout + done.stderr
        return done.stdout

    said = run("retrain", "--work-dir", str(tmp_path / "work"), "--since", T0.isoformat(),
               "--incidents-are-normal")  # fmt: skip
    for name in (WINDOWS, TRACES):
        assert f"{name} version 2 passed: better than the champion" in said
    assert f"{WINDOWS} version 2: waiting: 0 of 24 hours beside version 1" in run("promote")


def test_what_became_of_every_challenger_is_told(
    platform_db: str,
    champions: tuple[FetchedWindows, FetchedTraces],
    store: str,
    tmp_path: Path,
) -> None:
    """One is turned down, and one takes the place of a challenger still on trial."""
    from mlflow import MlflowClient

    client = MlflowClient(tracking_uri=store, registry_uri=store)
    shop_windows.register(champions[0].folder, uri=store)
    fast = replace(champions[0], version=1), champions[1]
    now = kept(traffic(range(LENGTH), down=down(), points=True))
    first = outcomes(planned(now), fast, tmp_path / "first")[WINDOWS]
    later = kept(traffic(range(LENGTH), down=down(), points=True, seed=1))
    second = outcomes(planned(later), fast, tmp_path / "second")[WINDOWS]
    usual = kept(traffic(range(LENGTH), down=down(), seed=5))
    worse = outcomes(planned(usual), fast, tmp_path / "worse")[WINDOWS]
    assert (first.decision.passed, second.decision.passed, worse.decision.passed) == (
        True, True, False,
    )  # fmt: skip
    with psycopg.connect(conninfo(platform_db), autocommit=True) as connection:
        connection.execute("DELETE FROM detector.model_events")
        for outcome in (first, worse, first, second):
            record(outcome, platform_db, uri=store)
        told = connection.execute(
            "SELECT version, kind, detail FROM detector.model_events ORDER BY event_id"
        ).fetchall()
        connection.execute("DELETE FROM detector.model_events")

    why = "version 4 took its place before its trial was over"
    assert told == [
        (2, "passed", first.decision.why),
        (3, "rejected", worse.decision.why),  # the one on trial stays on it
        (2, "passed", first.decision.why),  # the same files again: the same version
        (4, "passed", second.decision.why),
        (2, "dropped", why),
    ]
    tags = client.get_model_version(WINDOWS, "2").tags
    assert (tags["shadow_decision"], tags["shadow_why"]) == ("dropped", why)
    assert "shadow_decision" not in client.get_model_version(WINDOWS, "4").tags


def test_the_command_says_why_it_did_not_train(
    platform_db: str,
    store: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    command = ["retrain", "--database-url", platform_db, "--work-dir", str(tmp_path / "work")]

    monkeypatch.delenv("MLFLOW_TRACKING_URI", raising=False)
    assert cli.main(command) == 1
    assert "MLflow is not reachable" in capsys.readouterr().out

    monkeypatch.setenv("MLFLOW_TRACKING_URI", store)
    assert cli.main(command) == 0  # too little data is an answer, not a failure
    assert "not trained: 3 faults of chaos" in capsys.readouterr().out
    assert cli.main([*command, "--incidents-are-normal"]) == 1
    assert "needs --since" in capsys.readouterr().out
    # Nor is none at all: a server that was set up just now has nothing to be repaired.
    assert cli.main([*command, "--since", "2030-01-01"]) == 0
    assert "not trained: the detector has kept no minutes" in capsys.readouterr().out
    assert not (tmp_path / "work").exists()
