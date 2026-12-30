"""Tests for what comes of a challenger's trial (logad.promotion, logad promote, ADR 0106):
which minutes count, who wins, and what MLflow and platform-db are told.

That the detector then runs the new champion is services/detector/tests/test_service.py's."""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import polars as pl
import psycopg
import pytest

from chaos_controller.cli import migrate as migrate_chaos
from detector.cli import migrate as migrate_detector
from detector.model_events import DETAIL_CHARS, ModelEvent
from detector.shadow import ShadowMinute
from detector.store import Store as DetectorStore
from ingestor_testing import Database, database_container
from logad import cli, model_events, promotion, shop_registry
from logad.promotion import Answer, Trial, carry_out, examine_trial, judge, promote
from logad.retrain import TRACES, WINDOWS, RetrainSettings
from logad.shop import conninfo, faults_frame

T0 = datetime(2026, 12, 29, 10, 0, tzinfo=UTC)
MINUTE = timedelta(minutes=1)
SETTINGS = RetrainSettings(shadow_hours=1.0)
LENGTH = 90  # minutes on trial
FAULT = (30, 32.5)  # when a fault began and ended: minutes 30 to 32, and 33 as its margin


def trial(
    alerts: Sequence[int] = (),
    champion_alerts: Sequence[int] = (),
    *,
    minutes: Sequence[int] = range(LENGTH),
    faults: Sequence[tuple[float, float]] = (FAULT,),
    judged: int = 3,
    verdict_ms: float = 0.2,
    refused: str | None = None,
) -> Trial:
    rows = [
        (T0 + n * MINUTE, T0 + (n + 1) * MINUTE, judged, int(n in alerts),
         2 * (n in champion_alerts), verdict_ms)
        for n in minutes
    ]  # fmt: skip
    ran = [
        (n, "db_outage", "ended", None, T0 + begun * MINUTE, T0 + ended * MINUTE)
        for n, (begun, ended) in enumerate(faults, 1)
    ]
    return Trial(
        pl.DataFrame(rows, schema=promotion.MINUTE_COLUMNS, orient="row"),
        faults_frame(ran, T0 + LENGTH * MINUTE, 60),
        refused,
    )


def decided(one: Trial, **settings: Any) -> Answer:
    return judge(one, WINDOWS, 5, 4, replace(SETTINGS, **settings))


# ---------------------------------------------------------------- the marks


def test_every_minute_without_a_fault_is_ordinary_traffic() -> None:
    champion, challenger = examine_trial(trial(alerts=[31, 5, 60], champion_alerts=[33, 34, 29, 5]))

    # 30 to 33 meet the fault's span, which ends a minute after the fault.
    assert (champion.false_alarms, challenger.false_alarms) == (3, 2)
    assert champion.hours == challenger.hours == pytest.approx(86 / 60)
    assert (champion.caught, challenger.caught) == ((1,), (1,))
    assert champion.false_around == challenger.false_around == 0


def test_a_fault_that_was_not_watched_to_its_end_is_not_asked() -> None:
    watched = [n for n in range(LENGTH) if n != 31]
    for one in (trial(alerts=[30], minutes=watched), trial(alerts=[89], faults=[(88, 90.5)])):
        champion, challenger = examine_trial(one)
        assert (champion.faults, challenger.caught) == (0, ())
        assert challenger.false_alarms == 0  # and its minutes are no ordinary traffic


def test_each_of_several_faults_is_asked() -> None:
    """A day has several. An alert about any of them is right, and never a false alarm."""
    faults = [(10, 12.5), (30, 32.5), (50, 52.5)]
    champion, challenger = examine_trial(
        trial(alerts=[11, 31, 70], champion_alerts=[31, 12, 51, 70, 71], faults=faults)
    )

    assert (champion.faults, champion.caught, challenger.caught) == (3, (1, 2, 3), (1, 2))
    assert (champion.false_alarms, challenger.false_alarms) == (2, 1)
    assert champion.hours == pytest.approx((90 - 3 * 4) / 60)


def test_the_time_of_a_verdict_is_the_usual_one() -> None:
    """One slow minute of a busy machine says nothing about the model; nor does a minute
    without a request, which took no time."""
    slow = trial(verdict_ms=0.4)
    minutes = slow.minutes.with_columns(
        verdict_ms=pl.when(pl.col("start") == T0).then(50.0).otherwise(pl.col("verdict_ms"))
    )
    quiet = trial(minutes=range(200, 400), judged=0, verdict_ms=0.0).minutes

    champion, challenger = examine_trial(replace(slow, minutes=pl.concat([minutes, quiet])))

    assert (champion.verdict_ms, challenger.verdict_ms) == (0.0, 0.4)
    # One request is a verdict; without any there is no time to speak of.
    assert examine_trial(trial(judged=1, verdict_ms=0.4))[1].verdict_ms == 0.4
    assert examine_trial(trial(judged=0))[1].verdict_ms == 0.0


# ---------------------------------------------------------------- the decision


def test_a_trial_lasts_until_enough_minutes_were_judged() -> None:
    almost = decided(trial(minutes=range(59)))
    assert (almost.state, almost.why) == ("waiting", "0.9 of 1 hours beside version 4")
    assert decided(trial(minutes=range(60))).state == "promoted"
    assert decided(trial(minutes=range(60)), shadow_hours=1.1).state == "waiting"
    # Minutes in which the model had nothing to judge are not a trial.
    quiet = decided(trial(judged=0))
    assert (quiet.state, quiet.why) == ("waiting", "0 of 1 hours beside version 4")
    assert decided(trial(minutes=())).state == "waiting"
    assert decided(trial(judged=1)).state == "promoted"  # a single request is enough


def test_a_verdict_may_take_longer_than_in_the_exam() -> None:
    """The detector judges once a minute, on a machine that did other things since."""
    assert decided(trial(verdict_ms=9.5), verdict_budget_ms=1.0).state == "promoted"
    assert decided(trial(verdict_ms=9.5), shadow_verdict_ms=9.0).state == "dropped"


def test_a_challenger_as_good_as_the_champion_is_promoted() -> None:
    answer = decided(trial(alerts=[31, 5], champion_alerts=[30, 31, 7]))

    assert (answer.model, answer.state, answer.version, answer.champion_version) == (
        WINDOWS, "promoted", 5, 4
    )  # fmt: skip
    assert answer.why == (
        "as good as the champion (1 of 1 faults caught, the champion's 1; 0.70 false alarms an"
        " hour, the champion's 0.70), after 1.5 hours beside version 4"
    )
    assert answer.tags == {
        "shadow_hours": "1.5",
        "shadow_faults": "1",
        "shadow_caught": "1",
        "shadow_false_alarms_per_hour": "0.697674",
        "shadow_verdict_ms": "0.2",
        "shadow_champion_version": "4",
        "shadow_champion_caught": "1",
        "shadow_champion_false_alarms_per_hour": "0.697674",
    }


@pytest.mark.parametrize(
    ("one", "why"),
    [
        (trial(alerts=[31, 5, 6], champion_alerts=[31, 5]), "more false alarms (1.40 false"),
        (trial(alerts=[], champion_alerts=[31]), "finds the faults less well (0 of 1 faults"),
        (trial(verdict_ms=10.5), "too slow (a verdict takes 10.50 ms, and may take 10 ms)"),
        (trial(minutes=(), refused="ModelError: x"), "the detector refused it: ModelError: x"),
    ],
)
def test_a_challenger_that_is_worse_is_dropped(one: Trial, why: str) -> None:
    answer = decided(one)

    assert answer.state == "dropped"
    assert answer.why.startswith(why)


# ---------------------------------------------------------------- MLflow and platform-db


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    """A local MLflow store in a temp folder (MLflow 3 refuses one unless allowed)."""
    monkeypatch.setenv("MLFLOW_ALLOW_FILE_STORE", "true")
    monkeypatch.setenv("MLFLOW_DISABLE_TELEMETRY", "true")
    uri = (tmp_path / "mlruns").as_uri()
    monkeypatch.setenv("MLFLOW_TRACKING_URI", uri)
    return uri


@pytest.fixture(scope="module")
def database_once(docker: None) -> Iterator[Database]:
    with database_container() as database:
        migrate_chaos(database.url)
        migrate_detector(database.url)
        yield database


@pytest.fixture
def database(database_once: Database) -> Iterator[Database]:
    yield database_once
    database_once.execute(
        "TRUNCATE detector.shadow_minutes, detector.model_events, chaos.faults CASCADE"
    )


def register(tmp_path: Path, uri: str, name: str, *names: str | None) -> None:
    """A version of `name` for each alias given; None: without one."""
    for number, alias in enumerate(names, 1):
        folder = tmp_path / f"{name}-{number}"
        folder.mkdir()
        (folder / "model.json").write_text(f"{name} {number}", encoding="utf-8")
        shop_registry.register_folder(
            folder, name=name, description="", tags={"sha256": f"{number}" * 64},
            version_description="", uri=uri, alias=alias,
        )  # fmt: skip


def on_trial(
    database: Database,
    alerts: Mapping[str, Sequence[int]],
    *,
    beside: int = 1,
    minutes: Sequence[int] = range(LENGTH),
) -> None:
    """Version 2 of each model beside version `beside`, with the minutes it alerted in; the
    champion alerted in minutes 5, 6 and 31."""
    detector = DetectorStore(database.url)
    try:
        detector.save_shadow(
            [
                ShadowMinute(T0 + n * MINUTE, model, 2, beside, T0 + (n + 1) * MINUTE, 3,
                             int(n in own), int(n in (5, 6, 31)), 0.2)
                for model, own in alerts.items()
                for n in minutes
            ]
        )  # fmt: skip
    finally:
        detector.close()


def a_fault(database: Database) -> None:
    with psycopg.connect(conninfo(database.url), autocommit=True) as connection:
        connection.execute(
            "INSERT INTO chaos.faults (scenario, target, params, duration_s, requested_at,"
            " started_at, ended_at, status) VALUES ('db_outage', 'orders-db', '{}', 90, %s, %s,"
            " %s, 'ended')",
            (T0 + 30 * MINUTE, T0 + 30 * MINUTE, T0 + 32.5 * MINUTE),
        )


def events(database: Database) -> list[dict[str, Any]]:
    return database.rows("SELECT * FROM detector.model_events ORDER BY event_id")


def aliases(uri: str, name: str) -> dict[str, int]:
    return shop_registry.aliases(name, uri=uri)


def test_the_winner_takes_over_and_the_loser_is_dropped(
    database: Database, store: str, tmp_path: Path
) -> None:
    for name in (WINDOWS, TRACES):
        register(tmp_path, store, name, "champion", "challenger")
    a_fault(database)
    on_trial(database, {WINDOWS: [31, 5], TRACES: [5]})  # the second misses the fault

    shown = promote(database.url, uri=store, settings=SETTINGS, dry_run=True)
    assert events(database) == []
    assert aliases(store, WINDOWS) == {"champion": 1, "challenger": 2}

    before = datetime.now(UTC)
    answers = promote(database.url, uri=store, settings=SETTINGS)

    assert answers == shown  # what a dry run says is what is done
    windows, traces = answers
    assert (windows.state, traces.state) == ("promoted", "dropped")
    assert aliases(store, WINDOWS) == {"champion": 2}
    assert aliases(store, TRACES) == {"champion": 1}
    tags = shop_registry.version_tags(WINDOWS, 2, uri=store)
    assert (tags["shadow_decision"], tags["shadow_why"]) == ("promoted", windows.why)
    assert (tags["shadow_caught"], tags["sha256"]) == ("1", "2" * 64)
    tags = shop_registry.version_tags(TRACES, 2, uri=store)
    assert (tags["shadow_decision"], tags["shadow_why"]) == ("dropped", traces.why)

    told = [ModelEvent(**{k: v for k, v in row.items() if k != "event_id"}) for row in
            events(database)]  # fmt: skip
    assert all(before <= event.at <= datetime.now(UTC) for event in told)
    assert told == [
        ModelEvent(told[0].at, WINDOWS, "promoted", 2, "2" * 64, previous=1, detail=windows.why),
        ModelEvent(told[1].at, TRACES, "dropped", 2, "2" * 64, detail=traces.why),
    ]

    again = promote(database.url, uri=store, settings=SETTINGS)
    assert [(one.state, one.champion_version) for one in again] == [("none", 2), ("none", 1)]
    assert len(events(database)) == 2


def test_minutes_beside_an_earlier_champion_do_not_count(
    database: Database, store: str, tmp_path: Path
) -> None:
    """A person registered version 3 as the champion while version 2 was on trial."""
    register(tmp_path, store, WINDOWS, "champion", "challenger", "champion")
    on_trial(database, {WINDOWS: []})

    [windows, _] = promote(database.url, uri=store, settings=SETTINGS)

    assert (windows.state, windows.why) == ("waiting", "0 of 1 hours beside version 3")
    assert aliases(store, WINDOWS) == {"champion": 3, "challenger": 2}
    assert events(database) == []

    on_trial(database, {WINDOWS: []}, beside=3, minutes=range(100, 160))
    [windows, _] = promote(database.url, uri=store, settings=SETTINGS)
    assert windows.state == "promoted"
    assert windows.why.endswith("after 1.0 hours beside version 3")


def test_a_version_the_detector_refused_is_dropped_at_once(
    database: Database, store: str, tmp_path: Path
) -> None:
    for name in (WINDOWS, TRACES):
        register(tmp_path, store, name, "champion", "challenger")
    detector = DetectorStore(database.url)
    try:
        detector.save_model_events(
            [
                ModelEvent(T0, WINDOWS, "shadow", 2, detail="beside version 1"),
                ModelEvent(T0, WINDOWS, "refused", 2, "2" * 64, detail="ModelError: no services"),
                ModelEvent(T0, WINDOWS, "refused", 1, "1" * 64, detail="another version"),
                # Of an MLflow that was lost: other files with the same number.
                ModelEvent(T0, WINDOWS, "refused", 2, "9" * 64, detail="another model"),
                ModelEvent(T0, TRACES, "refused", 2, "9" * 64, detail="another model"),
            ]
        )
    finally:
        detector.close()

    windows, traces = promote(database.url, uri=store, settings=SETTINGS)

    assert (windows.state, windows.why) == (
        "dropped", "the detector refused it: ModelError: no services"
    )  # fmt: skip
    assert traces.state == "waiting"  # the other model's
    assert aliases(store, WINDOWS) == {"champion": 1}


def test_a_promotion_cut_short_is_finished_by_the_next_run(
    database: Database, store: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mlflow import MlflowClient

    register(tmp_path, store, WINDOWS, "champion", "challenger")
    on_trial(database, {WINDOWS: []})

    def fails(*_: Any) -> None:
        raise ConnectionError("MLflow is gone")

    with monkeypatch.context() as patch:
        patch.setattr(MlflowClient, "delete_registered_model_alias", fails)
        with pytest.raises(ConnectionError):
            promote(database.url, uri=store, settings=SETTINGS)
    assert aliases(store, WINDOWS) == {"champion": 2, "challenger": 2}
    assert events(database) == []  # nothing is told of what was not done

    [windows, _] = promote(database.url, uri=store, settings=SETTINGS)

    assert windows.state == "promoted"
    assert windows.why.startswith("as good as the champion (")
    assert aliases(store, WINDOWS) == {"champion": 2}
    [event] = events(database)
    assert (event["kind"], event["version"], event["previous"]) == ("promoted", 2, None)
    assert event["detail"] == windows.why


def test_a_challenger_made_the_champion_by_hand_is_no_challenger_any_more(
    database: Database, store: str, tmp_path: Path
) -> None:
    from mlflow import MlflowClient

    register(tmp_path, store, WINDOWS, "champion", "challenger")
    MlflowClient(store, store).set_registered_model_alias(WINDOWS, "champion", "2")

    [windows, _] = promote(database.url, uri=store, settings=SETTINGS)

    assert (windows.state, windows.why) == ("promoted", "it was made the champion by hand")
    assert aliases(store, WINDOWS) == {"champion": 2}


def test_a_challenger_without_a_champion_waits(
    database: Database, store: str, tmp_path: Path
) -> None:
    register(tmp_path, store, WINDOWS, "challenger")

    windows, traces = promote(database.url, uri=store, settings=SETTINGS)

    assert (windows.state, windows.why) == ("waiting", "there is no champion to judge beside")
    assert (traces.state, traces.champion_version) == ("none", None)  # not even registered


def test_a_long_reason_is_cut_as_the_detector_cuts_it(database: Database) -> None:
    assert model_events.DETAIL_CHARS == DETAIL_CHARS
    with model_events.told(database.url, WINDOWS, "dropped", 2, sha256=None, detail="x" * 900):
        assert events(database) == []  # not before it is done

    assert events(database)[0]["detail"] == "x" * DETAIL_CHARS


def test_nothing_is_carried_out_while_a_trial_goes_on() -> None:
    for state in ("none", "waiting"):
        carry_out(Answer(WINDOWS, state, "", 2, 1), "postgresql://nowhere", uri="nowhere")


# ---------------------------------------------------------------- the command


def test_the_command_says_what_was_decided(
    database: Database, store: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    params = tmp_path / "params.yaml"
    params.write_text("retraining: {shadow_hours: 1}", encoding="utf-8")
    command = ["promote", "--database-url", database.url, "--params", str(params)]
    register(tmp_path, store, WINDOWS, "champion", "challenger")

    assert cli.main(command) == 0
    said = capsys.readouterr().out.splitlines()
    assert said[-2:] == [
        "shop_windows version 2: waiting: 0 of 1 hours beside version 1",
        "shop_traces: no challenger",
    ]
    on_trial(database, {WINDOWS: []})
    assert cli.main([*command, "--dry-run"]) == 0
    assert "shop_windows version 2: would be promoted: as good as" in capsys.readouterr().out
    assert cli.main(command) == 0
    assert "shop_windows version 2: promoted: as good as" in capsys.readouterr().out
    assert aliases(store, WINDOWS) == {"champion": 2}


def test_the_command_waits_a_day_unless_told_otherwise(
    database: Database, store: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    register(tmp_path, store, WINDOWS, "champion", "challenger")
    on_trial(database, {WINDOWS: []})

    assert cli.main(["promote", "--database-url", database.url]) == 0

    assert "waiting: 1.5 of 24 hours beside version 1" in capsys.readouterr().out


def test_the_command_says_what_it_needs(
    database: Database,
    store: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from alembic import command as alembic

    from detector.cli import alembic_config

    register(tmp_path, store, WINDOWS, "champion", "challenger")
    alembic.downgrade(alembic_config(database.url), "0004")  # an older detector's tables
    try:
        assert cli.main(["promote", "--database-url", database.url]) == 1
    finally:
        migrate_detector(database.url)
    assert "nothing decided: platform-db has no detector.shadow_minutes" in capsys.readouterr().out

    nowhere = "postgresql://platform:secret-word@127.0.0.1:1/platform"
    assert cli.main(["promote", "--database-url", nowhere]) == 1
    said = capsys.readouterr().out
    assert "nothing decided: platform-db at 127.0.0.1:1/platform is not answering" in said
    assert "secret-word" not in said

    monkeypatch.delenv("MLFLOW_TRACKING_URI")
    assert cli.main(["promote", "--database-url", database.url]) == 1
    assert "MLflow is not reachable" in capsys.readouterr().out
