"""The whole detector against a real Redpanda and a real Postgres (Testcontainers), with
models trained by logad: what ADR 0037 promises, end to end. Each test gets its own
topics (logs.parsed with three partitions, as in Compose); the database is emptied
after each one.

The lines are made-up shop traffic with faults, sent as log-ingestor sends them: keyed
by service, each batch followed by a progress marker in every partition (ADR 0039). The
detector's verdicts are compared with the core's (detect.py) on the same
lines read in time order from one place: reading three partitions at their own speeds
must change nothing. A run lasts until the detector's clock (its watermark metric)
reaches where the core's ended, so a wrong verdict shows as a difference, not a wait.
"""

from __future__ import annotations

import json
import shutil
import threading
import time
import uuid
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from confluent_kafka import Producer
from prometheus_client import REGISTRY

from contracts_testing import errors, undeclared_fields
from detector import metrics
from detector.champion import TRACES, WINDOWS
from detector.config import Settings
from detector.detect import Detector, Finding, WindowScore
from detector.drift import LINES_OVER, SCORES_OVER, Drift, divergence
from detector.lines import Line
from detector.models import TRACE_MANIFEST, WINDOW_MANIFEST, Models, sha256
from detector.runner import TopicError, serve
from detector.store import Store
from detector.training import TrainingData, TrainingMinute
from detector.verdicts import anomaly_of
from detector.windows import ServiceWindow, window_start
from detector_testing import (
    MINUTE,
    ORDERS,
    SEEN,
    T0,
    RunningDetector,
    Trained,
    event_json,
    lines_of,
    retuned,
    shop_rows,
    trace_anomaly,
    window_score,
)
from ingestor_testing import Database, Kafka, Sent, wait_until
from logad import shop_traces as st
from logad import shop_windows as sw
from logad.promotion import promote
from logad.retrain import RetrainSettings
from logad.shop_registry import CHALLENGER, aliases, register_folder
from py_common import progress
from py_common.contracts import Anomaly, DetectorProgress, IngestProgress
from unready_testing import Unready

GROUP = "detector"
PARTITIONS = 3  # logs.parsed's, as in Compose


@dataclass(frozen=True)
class Surroundings:
    """The detector's surroundings in one test: its topics, Redpanda, Postgres, models."""

    kafka: Kafka
    database: Database
    trained: Trained
    parsed: str
    anomalies: str
    latest: list[datetime] = field(default_factory=list)  # the latest line time sent

    def settings(self, **changes: Any) -> Settings:
        values: dict[str, Any] = {
            "kafka_brokers": self.kafka.brokers,
            "parsed_topic": self.parsed,
            "anomalies_topic": self.anomalies,
            "group_id": GROUP,
            "start_from": "earliest",
            "models_from": "folders",  # the registry: test_a_new_champion_...
            "traces_dir": self.trained.traces,
            "windows_dir": self.trained.windows,
            "database_url": self.database.url,
            "host": "127.0.0.1",
            "metrics_port": 0,  # any free port: the stack's detector may be using 8130
            "batch_wait_ms": 100,
            "training_days": 3_650,  # the tests' lines are of 2026
        }
        return Settings(**{**values, **changes})

    def send(self, lines: Sequence[Line]) -> None:
        """One batch, as log-ingestor sends it: the lines keyed by service, then a
        progress marker in every partition with the latest line time sent so far."""
        producer = Producer({"bootstrap.servers": self.kafka.brokers})
        for one in lines:
            producer.produce(self.parsed, value=event_json(one), key=one.service.encode())
        times = [*self.latest, *(one.time for one in lines)]
        if times:
            self.latest[:] = [max(times)]  # it never goes back
            marker = IngestProgress(latest=self.latest[0]).model_dump_json().encode()
            for partition in range(PARTITIONS):
                producer.produce(self.parsed, value=marker, partition=partition,
                                 headers=progress.HEADERS)  # fmt: skip
        assert producer.flush(30) == 0

    def stream(self, lines: Sequence[Line]) -> None:
        """As log-ingestor sends them while the detector runs: a batch of a few seconds
        of lines at a time."""
        bursts: dict[int, list[Line]] = {}
        for one in lines:
            bursts.setdefault(int(one.time.timestamp()) // 3, []).append(one)
        for burst in bursts.values():
            self.send(burst)
            time.sleep(0.02)

    def run_until(self, done: Callable[[], bool], **changes: Any) -> None:
        """Runs the detector until `done`, every line is marked as read and every anomaly
        as sent, then stops it."""
        with RunningDetector(self.settings(**changes)) as detector:
            wait_until(
                lambda: (
                    not detector.running or (done() and self.unread() == 0 and self.unsent() == 0)
                )
            )
        assert detector.error is None

    def run_until_clock(self, watermark: datetime | None, **changes: Any) -> None:
        """Runs the detector until its clock is at `watermark`, then stops it."""
        assert watermark is not None
        metrics.WATERMARK.set(0)  # not a previous run's
        self.run_until(
            lambda: (
                REGISTRY.get_sample_value("detector_watermark_timestamp_seconds")
                == watermark.timestamp()
            ),
            **changes,
        )

    def unread(self) -> int:
        return self.kafka.unread(GROUP, self.parsed)

    def scores(self) -> list[dict[str, Any]]:
        return self.database.rows("SELECT * FROM detector.window_scores")

    def stored(self) -> list[dict[str, Any]]:
        return self.database.rows("SELECT * FROM detector.anomalies")

    def sent(self) -> list[Sent]:
        """The anomalies sent, without the progress markers."""
        return [s for s in self.kafka.read_all(self.anomalies) if not s.is_progress]

    def markers(self) -> list[datetime]:
        """The progress markers' times (ADR 0040), checking what they promise: the time
        never goes back, and no anomaly ending at or before it comes after it."""
        on_topic = self.kafka.read_all(self.anomalies)
        judged: list[datetime] = []
        for n, message in enumerate(on_topic):
            if not message.is_progress:
                continue
            assert message.key is None
            judged.append(DetectorProgress.model_validate(message.value).judged_until)
            later = [m.value for m in on_topic[n + 1 :] if not m.is_progress]
            assert all(datetime.fromisoformat(a["end"]) > judged[-1] for a in later)
        assert judged == sorted(judged)
        return judged

    def unsent(self) -> int:
        sql = "SELECT count(*) FROM detector.anomalies WHERE published_at IS NULL"
        return int(self.database.scalar(sql))

    def model_events(self) -> list[tuple[str, str, int | None, int | None, str | None]]:
        """(model, kind, version, previous, sha256) of each model event, in order."""
        rows = self.database.rows("SELECT * FROM detector.model_events ORDER BY event_id")
        return [(r["model"], r["kind"], r["version"], r["previous"], r["sha256"]) for r in rows]


@pytest.fixture
def surroundings(kafka: Kafka, database: Database, trained: Trained) -> Surroundings:
    suffix = uuid.uuid4().hex[:8]
    surroundings = Surroundings(
        kafka, database, trained, f"logs.parsed.{suffix}", f"anomalies.{suffix}"
    )
    kafka.create_topics(surroundings.parsed, partitions=PARTITIONS)
    kafka.create_topics(surroundings.anomalies, partitions=1)
    return surroundings


@dataclass(frozen=True)
class Verdicts:
    scores: list[WindowScore]
    found: list[Anomaly]
    watermark: datetime | None  # where the core's clock ended
    training: list[TrainingMinute]


def core(trained: Trained, lines: Sequence[Line]) -> Verdicts:
    """What the core makes of the lines, read in time order from one source."""
    detector = Detector(Models.load(trained.traces, trained.windows), keep_training=True)
    found = [finding for one in lines for finding in detector.add(one)]
    scores = [f for f in found if isinstance(f, WindowScore)]
    anomalies = [a for f in found if (a := anomaly_of(f, SEEN)) is not None]
    return Verdicts(scores, anomalies, detector.watermark, detector.take_training())


def without_detected_at(anomaly: Anomaly | dict[str, Any]) -> dict[str, Any]:
    values = anomaly if isinstance(anomaly, dict) else anomaly.model_dump(mode="json")
    return {name: value for name, value in values.items() if name != "detected_at"}


def test_it_finds_what_the_core_finds_in_the_same_lines(surroundings: Surroundings) -> None:
    rows = shop_rows(T0, 9, seed=3, broken=[3], silent_payments=[5], slow=[6], new_route=[7])
    lines = lines_of(rows)
    expected = core(surroundings.trained, lines)
    assert {a.kind for a in expected.found} == {"window", "trace"}  # the faults are found
    surroundings.send(lines)

    surroundings.run_until_clock(expected.watermark)

    assert {
        (r["start_at"], r["service"], r["score"], r["alert"]) for r in surroundings.scores()
    } == {(s.start, s.service, s.score, s.alert) for s in expected.scores}
    stored = {row["anomaly_id"]: row for row in surroundings.stored()}
    assert set(stored) == {a.anomaly_id for a in expected.found}
    sent = surroundings.sent()
    assert Counter(s.value["anomaly_id"] for s in sent) == Counter(set(stored))  # once each
    by_id = {a.anomaly_id: a for a in expected.found}
    for message in sent:
        assert errors("anomalies", message.value) == []
        assert undeclared_fields("anomalies", message.value) == set()
        assert message.key == message.value["services"][0].encode()
        assert without_detected_at(message.value) == without_detected_at(
            by_id[message.value["anomaly_id"]]
        )
    assert all(row["published_at"] is not None for row in stored.values())
    assert surroundings.markers()  # a backlog read in a few batches: a marker or two
    # What the core keeps for the training (ADR 0104), stored whole.
    kept = surroundings.database.rows(
        "SELECT start_at, service, keys, lines FROM detector.training_windows"
    )
    assert expected.training
    assert {(r["start_at"], r["service"]): (r["keys"], r["lines"]) for r in kept} == {
        (w.start, w.service): (w.keys, w.lines) for m in expected.training for w in m.windows
    }
    patterns = surroundings.database.rows(
        "SELECT start_at, keys, traces, errors FROM detector.training_traces"
    )
    assert {(r["start_at"], tuple(r["keys"])): (r["traces"], r["errors"]) for r in patterns} == {
        (t.start, t.pattern): (t.traces, t.errors) for m in expected.training for t in m.traces
    }
    # What it ran (ADR 0046): both models from their folders, so no version.
    trained = surroundings.trained
    assert surroundings.model_events() == [
        ("shop_traces", "loaded", None, None, sha256(trained.traces / TRACE_MANIFEST)),
        ("shop_windows", "loaded", None, None, sha256(trained.windows / WINDOW_MANIFEST)),
    ]
    # The lines really were spread: at least two partitions had some.
    sent_lines = [s for s in surroundings.kafka.read_all(surroundings.parsed) if not s.is_progress]
    assert len({s.partition for s in sent_lines}) >= 2


def test_lines_that_come_while_it_runs_give_the_same_verdicts(
    surroundings: Surroundings, monkeypatch: pytest.MonkeyPatch
) -> None:
    # As log-ingestor sends them: a few seconds of lines at a time, each batch with its
    # markers, so the partitions are read to their end again and again before more come.
    lines = lines_of(shop_rows(T0, 7, seed=5, broken=[3], silent_payments=[4]))
    expected = core(surroundings.trained, lines)
    metrics.WATERMARK.set(0)
    marked: Counter[str] = Counter()
    original = Detector.progress

    def counted(detector: Detector, source: str, latest: datetime) -> list[Finding]:
        marked[source] += 1
        return original(detector, source, latest)

    monkeypatch.setattr(Detector, "progress", counted)

    assert expected.watermark is not None
    end = expected.watermark.timestamp()

    with RunningDetector(surroundings.settings()) as detector:
        surroundings.stream(lines)
        wait_until(
            lambda: (
                not detector.running
                or REGISTRY.get_sample_value("detector_watermark_timestamp_seconds") == end
            )
        )
        wait_until(lambda: not detector.running or surroundings.unsent() == 0)
    assert detector.error is None

    assert {(r["start_at"], r["service"], r["score"]) for r in surroundings.scores()} == {
        (s.start, s.service, s.score) for s in expected.scores
    }
    stored = {row["anomaly_id"] for row in surroundings.stored()}
    assert stored == {a.anomaly_id for a in expected.found}
    # Every partition moved on by its markers, again and again.
    assert len(marked) == PARTITIONS, marked
    assert min(marked.values()) > 10, marked
    # Read as it came, judged time entered each minute in turn: a progress marker each.
    judged = surroundings.markers()
    assert len({window_start(t, MINUTE) for t in judged}) == len(judged) >= 5, judged


def test_minutes_of_lines_at_once_after_it_caught_up_give_the_same_verdicts(
    surroundings: Surroundings,
) -> None:
    """A backlog sent at once, as when the pipeline was down for minutes: every partition
    was read to its end, then one can be read far ahead of the others. Their markers come
    after their lines, so they hold the clock back until those are read (ADR 0039)."""
    lines = lines_of(shop_rows(T0, 10, seed=6, broken=[6], silent_payments=[8]))
    cut = T0 + 3 * MINUTE
    before, after = [x for x in lines if x.time < cut], [x for x in lines if x.time >= cut]
    first, expected = core(surroundings.trained, before), core(surroundings.trained, lines)
    assert first.watermark is not None
    assert expected.watermark is not None
    caught_up, end = first.watermark.timestamp(), expected.watermark.timestamp()
    late = REGISTRY.get_sample_value("detector_late_lines_total", {"what": "window"}) or 0.0
    metrics.WATERMARK.set(0)
    surroundings.send(before)

    def at(timestamp: float) -> bool:
        return REGISTRY.get_sample_value("detector_watermark_timestamp_seconds") == timestamp

    with RunningDetector(surroundings.settings()) as detector:
        wait_until(lambda: not detector.running or at(caught_up))
        surroundings.send(after)  # seven minutes at once
        wait_until(lambda: not detector.running or at(end))
    assert detector.error is None

    assert REGISTRY.get_sample_value("detector_late_lines_total", {"what": "window"}) == late
    assert {(r["start_at"], r["service"], r["score"]) for r in surroundings.scores()} == {
        (x.start, x.service, x.score) for x in expected.scores
    }
    assert {row["anomaly_id"] for row in surroundings.stored()} == {
        a.anomaly_id for a in expected.found
    }


def test_a_restart_reads_on_from_where_it_stopped(surroundings: Surroundings) -> None:
    lines = lines_of(shop_rows(T0, 12, seed=4, broken=[3, 9]))
    cut = T0 + 6 * MINUTE
    before, after = [x for x in lines if x.time < cut], [x for x in lines if x.time >= cut]
    first = core(surroundings.trained, before)
    surroundings.send(before)
    surroundings.run_until_clock(first.watermark)

    # Started again on lines it has not read: its first minute is a warm-up again.
    second = core(surroundings.trained, after)
    surroundings.send(after)
    surroundings.run_until_clock(second.watermark)

    starts = {row["start_at"] for row in surroundings.scores()}
    assert starts == {s.start for s in first.scores} | {s.start for s in second.scores}
    # The minute still open when it stopped, and the warm-up after the restart.
    assert starts.isdisjoint({cut - MINUTE, cut})
    stored = {row["anomaly_id"] for row in surroundings.stored()}
    assert stored == {a.anomaly_id for a in first.found + second.found}
    assert sorted(s.value["anomaly_id"] for s in surroundings.sent()) == sorted(stored)


def test_it_reads_although_redpanda_was_not_ready_at_first(surroundings: Surroundings) -> None:
    """As on a new installation, where it could go on without ever reading, and healthy."""
    lines = lines_of(shop_rows(T0, 4, seed=4, broken=[2]))
    expected = core(surroundings.trained, lines)
    surroundings.send(lines)
    with Unready(surroundings.kafka.brokers, times=2) as redpanda:
        surroundings.run_until_clock(expected.watermark, kafka_brokers=redpanda.brokers)
    assert redpanda.asked > 2
    assert {row["anomaly_id"] for row in surroundings.stored()} == {
        a.anomaly_id for a in expected.found
    }


def test_the_drift_is_known_at_once_after_a_restart(surroundings: Surroundings) -> None:
    """From the scores that this model stored before it (ADR 0103), and the minutes kept
    for the training (ADR 0104)."""
    model = Models.load(surroundings.trained.traces, surroundings.trained.windows).windows
    scores = [
        window_score(service=name, start=T0 - i * MINUTE, score=0.0, threshold=one.threshold,
                     model_version=None)
        for name, one in model.services.items()
        for i in range(1, SCORES_OVER // MINUTE + 1)
    ]  # fmt: skip
    wrote = ServiceWindow(keys=Counter({"a line training never saw": 2}), lines=2)
    data = TrainingData(MINUTE)
    for i in range(1, LINES_OVER // MINUTE + 1):
        for name in model.services:
            data.window(name, T0 - i * MINUTE, wrote)
    store = Store(surroundings.database.url)
    try:
        store.save(scores, [], SEEN, data.take(T0))
    finally:
        store.close()
    metrics.drift(dict.fromkeys(model.services, Drift()))

    surroundings.run_until(lambda: True)

    for name, one in model.services.items():
        assert one.normal is not None
        lowest = [1, *[0] * (len(one.normal.score_minutes) - 1)]
        drift = REGISTRY.get_sample_value("detector_drift_scores", {"service": name})
        assert drift == pytest.approx(divergence(one.normal.score_minutes, lowest))
        # Not one line in common with the training.
        assert REGISTRY.get_sample_value("detector_drift_lines", {"service": name}) == 1.0


def test_minutes_too_old_for_the_training_are_deleted(surroundings: Surroundings) -> None:
    data = TrainingData(MINUTE)
    today = window_start(datetime.now(UTC), MINUTE)
    for start in (today - timedelta(days=2), today):
        data.window(ORDERS, start, ServiceWindow())
    store = Store(surroundings.database.url)
    try:
        store.save([], [], SEEN, data.take(today + MINUTE))
    finally:
        store.close()

    kept = "SELECT array_agg(start_at) FROM detector.training_windows"
    surroundings.run_until(lambda: surroundings.database.scalar(kept) == [today], training_days=1)


def test_anomalies_a_crash_left_unsent_are_sent_at_the_next_start(
    surroundings: Surroundings,
) -> None:
    left = [a for f in (window_score(), trace_anomaly()) if (a := anomaly_of(f, SEEN))]
    store = Store(surroundings.database.url)
    try:
        store.save([window_score()], left, SEEN)
    finally:
        store.close()
    assert surroundings.unsent() == 2

    surroundings.run_until(lambda: True)  # until nothing is left unsent

    sent = surroundings.sent()
    assert sorted(s.value["anomaly_id"] for s in sent) == sorted(a.anomaly_id for a in left)
    assert {s.key for s in sent} == {b"shop-orders", b"shop-storefront"}


@pytest.mark.parametrize("topic", ["parsed_topic", "anomalies_topic"])
def test_it_stops_at_once_if_a_topic_is_missing(surroundings: Surroundings, topic: str) -> None:
    settings = surroundings.settings(**{topic: "no.such.topic"})

    with pytest.raises(TopicError, match=r"topic no\.such\.topic"):
        serve(settings, threading.Event())


def test_a_new_champion_is_swapped_in_while_it_runs(
    surroundings: Surroundings, mlflow_server: str, tmp_path: Path
) -> None:
    """logad registers a window model with doubled thresholds in a real MLflow while the
    detector runs: the minutes judged after its next check carry version 2 and its
    thresholds, the earlier ones version 1, and the scores stay the core's."""
    trained = surroundings.trained
    st.register(trained.traces, uri=mlflow_server)
    sw.register(trained.windows, uri=mlflow_server)
    settings = surroundings.settings(
        models_from="registry",
        registry_url=mlflow_server,
        model_cache_dir=tmp_path / "models",
        model_check_s=1.0,
    )
    lines = lines_of(shop_rows(T0, 10, seed=6))
    cut = T0 + 5 * MINUTE  # minute 4 stays open until lines after the cut come
    before, after = [x for x in lines if x.time < cut], [x for x in lines if x.time >= cut]
    expected = core(trained, lines)
    assert expected.watermark is not None
    end = expected.watermark.timestamp()
    metrics.WATERMARK.set(0)
    metrics.MODEL_VERSION.labels(model="shop_windows").set(0)

    def windows_version() -> float | None:
        return REGISTRY.get_sample_value("detector_model_version", {"model": "shop_windows"})

    def late() -> float:
        return REGISTRY.get_sample_value("detector_late_lines_total", {"what": "window"}) or 0.0

    late_before = late()

    surroundings.send(before)  # there before it starts: every partition has lines
    with RunningDetector(settings) as detector:
        wait_until(lambda: not detector.running or len(surroundings.scores()) > 0)
        assert windows_version() == 1
        sw.register(retuned(trained.windows, tmp_path / "v2", factor=2.0), uri=mlflow_server)
        wait_until(lambda: not detector.running or windows_version() == 2)
        surroundings.stream(after)
        wait_until(
            lambda: (
                not detector.running
                or REGISTRY.get_sample_value("detector_watermark_timestamp_seconds") == end
            )
        )
    assert detector.error is None
    assert late() == late_before  # every line counted in its window

    rows = surroundings.scores()
    starts = {v: {r["start_at"] for r in rows if r["model_version"] == v} for v in (1, 2)}
    assert {r["model_version"] for r in rows} == {1, 2}
    assert max(starts[1]) < min(starts[2])  # swapped once, between minutes
    assert {(r["start_at"], r["service"], r["score"]) for r in rows} == {
        (x.start, x.service, x.score) for x in expected.scores
    }
    first = Models.load(trained.traces, trained.windows).windows.services
    for row in rows:
        assert row["threshold"] == first[row["service"]].threshold * row["model_version"]
    # What it ran (ADR 0046): version 1 of both at start, then the window model's swap.
    assert [event[:4] for event in surroundings.model_events()] == [
        ("shop_traces", "loaded", 1, None),
        ("shop_windows", "loaded", 1, None),
        ("shop_windows", "swapped", 2, 1),
    ]


def one_pattern_only(traces: Path, dest: Path) -> Path:
    """A trace model that knows a single pattern: it alerts about nearly every request."""
    shutil.copytree(traces, dest)
    path = dest / TRACE_MANIFEST
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest["patterns"] = manifest["patterns"][:1]
    manifest["keys"] = sorted(set(manifest["patterns"][0]["keys"]))
    path.write_text(json.dumps(manifest), encoding="utf-8")
    return dest


def by_minute(verdicts: Verdicts, kind: str) -> Counter[datetime]:
    """How many alerts of one kind each minute has."""
    return Counter(
        a.start if kind == "window" else window_start(a.end, MINUTE)
        for a in verdicts.found
        if a.kind == kind
    )


def test_a_challenger_alerts_nobody_until_it_is_promoted_and_then_runs(
    surroundings: Surroundings, mlflow_server: str, tmp_path: Path
) -> None:
    """The whole way of a new version (ADR 0106), with everything real: two challengers judge
    beside their champions while the detector runs. The window model's is calmer and takes
    over without a restart. The trace model's would alert all the time and is dropped; nobody
    ever hears of it."""
    trained = surroundings.trained
    calm = retuned(trained.windows, tmp_path / "calm", factor=3.0)
    nervous = one_pattern_only(trained.traces, tmp_path / "nervous")
    st.register(trained.traces, uri=mlflow_server)
    sw.register(trained.windows, uri=mlflow_server)
    for name, module, folder in ((TRACES, st, nervous), (WINDOWS, sw, calm)):
        version = register_folder(
            folder, name=name, description="", tags=module.version_tags(folder),
            version_description="", uri=mlflow_server, alias=CHALLENGER,
        )  # fmt: skip
        assert version == 2
    settings = surroundings.settings(
        models_from="registry",
        registry_url=mlflow_server,
        model_cache_dir=tmp_path / "models",
        model_check_s=1.0,
    )
    lines = lines_of(shop_rows(T0, 16, seed=8, broken=[3, 12], slow=[5]))
    cut = T0 + 9 * MINUTE  # the minutes from 1 to 7 are judged before anything is decided
    before, after = [x for x in lines if x.time < cut], [x for x in lines if x.time >= cut]
    old = core(trained, lines)
    new = core(replace(trained, windows=calm), lines)
    other = core(replace(trained, traces=nervous), lines)
    assert old.watermark is not None
    end = old.watermark.timestamp()
    metrics.WATERMARK.set(0)
    for name in (TRACES, WINDOWS):
        metrics.MODEL_VERSION.labels(model=name).set(0)

    def version_of(name: str, metric: str = "detector_model_version") -> float | None:
        return REGISTRY.get_sample_value(metric, {"model": name})

    def watched() -> list[dict[str, Any]]:
        return surroundings.database.rows("SELECT * FROM detector.shadow_minutes ORDER BY start_at")

    def wait(done: Callable[[], bool]) -> None:
        wait_until(lambda: not detector.running or done())
        assert detector.error is None

    with RunningDetector(settings) as detector:
        wait(lambda: version_of(TRACES, "detector_challenger_version") == 2)
        wait(lambda: version_of(WINDOWS, "detector_challenger_version") == 2)
        surroundings.send(before)
        judged = [T0 + n * MINUTE for n in range(1, 8)]
        wait(lambda: len(watched()) == 2 * len(judged))
        on_trial = watched()

        windows, traces = promote(
            surroundings.database.url, uri=mlflow_server, settings=RetrainSettings(shadow_hours=0.1)
        )

        assert (windows.state, traces.state) == ("promoted", "dropped"), (windows, traces)
        wait(lambda: version_of(WINDOWS) == 2)
        wait(lambda: version_of(TRACES, "detector_challenger_version") is None)
        surroundings.stream(after)
        wait(lambda: REGISTRY.get_sample_value("detector_watermark_timestamp_seconds") == end)
        wait(lambda: surroundings.unsent() == 0)
    assert detector.error is None

    # Each minute of the trial: what both would have said of it, as the core says it.
    for name, kind, challenger in ((WINDOWS, "window", new), (TRACES, "trace", other)):
        rows = [row for row in on_trial if row["model"] == name]
        assert [row["start_at"] for row in rows] == judged
        assert {(row["version"], row["champion_version"]) for row in rows} == {(2, 1)}
        for column, verdicts in (("champion_alerts", old), ("alerts", challenger)):
            alerts = by_minute(verdicts, kind)
            assert [row[column] for row in rows] == [alerts[start] for start in judged], column
    assert all(row["alerts"] > 0 for row in on_trial if row["model"] == TRACES)
    assert len(watched()) == len(on_trial)  # nothing is on trial any more

    # Everyone else heard of the champions' anomalies only: the old one's, then the new one's.
    first_new = min(r["start_at"] for r in surroundings.scores() if r["model_version"] == 2)
    assert first_new == T0 + 8 * MINUTE  # the first minute that ended after the swap
    expected = {(a.kind, 1, a.start) for a in old.found if a.kind == "trace" or a.start < first_new}
    expected |= {("window", 2, a.start) for a in new.found if a.kind == "window"
                 and a.start >= first_new}  # fmt: skip
    assert {version for _, version, _ in expected} == {1, 2}
    stored = surroundings.stored()
    assert {(r["kind"], r["model_version"], r["start_at"]) for r in stored} == expected
    assert sorted(s.value["anomaly_id"] for s in surroundings.sent()) == sorted(
        row["anomaly_id"] for row in stored
    )

    assert aliases(WINDOWS, uri=mlflow_server) == {"champion": 2}
    assert aliases(TRACES, uri=mlflow_server) == {"champion": 1}
    # Each model's way. The detector may swap the one before logad has dropped the other.
    way = [event[:4] for event in surroundings.model_events()]
    assert [event for event in way if event[0] == WINDOWS] == [
        (WINDOWS, "loaded", 1, None),
        (WINDOWS, "shadow", 2, None),
        (WINDOWS, "promoted", 2, 1),
        (WINDOWS, "swapped", 2, 1),
    ]
    assert [event for event in way if event[0] == TRACES] == [
        (TRACES, "loaded", 1, None),
        (TRACES, "shadow", 2, None),
        (TRACES, "dropped", 2, None),
    ]
