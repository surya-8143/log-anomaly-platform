"""Whether a challenger becomes the champion, after its time beside it (task 12.3, ADR 0106).

A version that beat the champion in the retraining's exam (``logad.retrain``) has the alias
``challenger``. The detector lets it judge the same live minutes, and stores what both say
(``detector.shadow_minutes``); nobody is alerted by it. :func:`promote` looks at every
challenger and answers one of:

===========  =================================================================================
State        When
===========  =================================================================================
none         the model has no challenger
waiting      it has judged fewer than ``shadow_hours`` of minutes beside today's champion
promoted     it was as good as the champion on them: it is the champion from now on, and the
             detector swaps to it by itself (ADR 0038)
dropped      it was not, or the detector refused it: its alias is taken away
===========  =================================================================================

**As good** is measured on what really happened in those minutes, with the marks of the
retraining's exam (``logad.gate``): the faults of chaos that were caught, and how many of the
other minutes alerted. Minutes beside an earlier champion do not count: it is this one that
the challenger has to replace.

A decision is stored three times: as the alias, as tags of the version, and as a model event.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from contextlib import nullcontext
from dataclasses import dataclass, field
from datetime import timedelta
from typing import TYPE_CHECKING, Any, Literal

import polars as pl

from logad import shop_registry
from logad.chaos_eval import DEFAULT_MARGIN_S
from logad.gate import Exam, Questions, Span, confirm, examine
from logad.model_events import told
from logad.retrain import TRACES, WINDOWS, RetrainSettings, whole_faults
from logad.schemas import SHOP_TIME
from logad.shop import EPOCH, ExportError, Period, connect, faults_frame, has_table, read_faults
from logad.unattended import alone

if TYPE_CHECKING:
    import psycopg

State = Literal["none", "waiting", "promoted", "dropped"]

MINUTES_SQL = """
SELECT start_at, end_at, judged, alerts, champion_alerts, verdict_ms
FROM detector.shadow_minutes
WHERE model = %s AND version = %s AND champion_version = %s
ORDER BY start_at
"""
MINUTE_COLUMNS: dict[str, pl.DataType] = {
    "start": SHOP_TIME,
    "end": SHOP_TIME,
    "judged": pl.Int64(),
    "alerts": pl.Int64(),
    "champion_alerts": pl.Int64(),
    "verdict_ms": pl.Float64(),
}
# By its files as well: an MLflow that was lost and set up again counts from 1 once more.
REFUSED_SQL = """
SELECT detail FROM detector.model_events
WHERE model = %s AND version = %s AND sha256 = %s AND kind = 'refused'
ORDER BY event_id DESC LIMIT 1
"""


@dataclass(frozen=True)
class Trial:
    """What the detector stored of one challenger."""

    minutes: pl.DataFrame  # MINUTE_COLUMNS, by start: those beside today's champion
    faults: pl.DataFrame  # as logad.shop.faults_frame gives them
    refused: str | None = None  # why the detector refused the version, if it did

    @property
    def hours(self) -> float:
        """How long it has judged. A minute without a request says nothing about the trace
        model, so it does not count."""
        judged = self.minutes.filter(pl.col("judged") > 0)
        if judged.is_empty():
            return 0.0
        length: timedelta = judged["end"][0] - judged["start"][0]
        return judged.height * length / timedelta(hours=1)


@dataclass(frozen=True)
class Answer:
    """What was decided about one model's challenger, if there is one."""

    model: str
    state: State
    why: str
    version: int | None = None  # the challenger's
    champion_version: int | None = None
    tags: Mapping[str, str] = field(default_factory=dict)  # its marks


def examine_trial(trial: Trial) -> tuple[Exam, Exam]:
    """The champion's and the challenger's marks on the minutes that both judged."""
    minutes = trial.minutes
    starts = minutes.get_column("start")
    length: timedelta = minutes["end"][0] - minutes["start"][0]
    spans = tuple(Span(f["id"], f["start"], f["end"]) for f in trial.faults.to_dicts())
    asked = whole_faults(trial.faults, starts, length)
    questions = Questions(
        length=length,
        spans=spans,
        asked=frozenset(span.id for span in asked),
        around=frozenset(m for m in starts if any(span.meets(m, length) for span in asked)),
        ordinary=frozenset(m for m in starts if not any(s.meets(m, length) for s in spans)),
    )
    timed = minutes.filter(pl.col("judged") > 0)["verdict_ms"].median()
    champion, challenger = (
        examine(questions, set(minutes.filter(pl.col(alerts) > 0)["start"]), verdict_ms)
        for alerts, verdict_ms in (("champion_alerts", 0.0), ("alerts", float(timed or 0.0)))  # type: ignore[arg-type]
    )
    return champion, challenger


def judge(
    trial: Trial, model: str, version: int, champion: int, settings: RetrainSettings
) -> Answer:
    """What is to be done with the challenger `version`; does nothing yet."""
    if trial.refused is not None:
        why = f"the detector refused it: {trial.refused}"
        return Answer(model, "dropped", why, version, champion)
    hours, needed = trial.hours, settings.shadow_hours
    if hours < needed:
        so_far = math.floor(hours * 10) / 10  # never "24.0 of 24"
        why = f"{so_far:g} of {needed:g} hours beside version {champion}"
        return Answer(model, "waiting", why, version, champion)
    old, new = examine_trial(trial)
    decision = confirm(old, new, settings.shadow_verdict_ms)
    return Answer(
        model,
        "promoted" if decision.passed else "dropped",
        f"{decision.why}, after {hours:.1f} hours beside version {champion}",
        version,
        champion,
        {
            "shadow_hours": f"{hours:.4g}",
            "shadow_faults": str(new.faults),
            "shadow_caught": str(len(new.caught)),
            "shadow_false_alarms_per_hour": f"{new.false_alarms_per_hour:.6g}",
            "shadow_verdict_ms": f"{new.verdict_ms:.6g}",
            "shadow_champion_version": str(champion),
            "shadow_champion_caught": str(len(old.caught)),
            "shadow_champion_false_alarms_per_hour": f"{old.false_alarms_per_hour:.6g}",
        },
    )


# ---------------------------------------------------------------- platform-db and MLflow


def read_trial(
    database_url: str, model: str, version: int, sha256: str, champion: int, margin_s: int
) -> Trial:
    with connect(database_url) as connection:
        if not has_table(connection, "detector.shadow_minutes"):
            raise ExportError(
                "platform-db has no detector.shadow_minutes: start the detector"
                " (`task up PROFILES=pipeline,ml,detector`), which makes it"
            )
        rows = connection.execute(MINUTES_SQL, (model, version, champion)).fetchall()
        minutes = pl.DataFrame(rows, schema=MINUTE_COLUMNS, orient="row")
        refused = connection.execute(REFUSED_SQL, (model, version, sha256)).fetchone()
        return Trial(
            minutes,
            _faults(connection, minutes, margin_s),
            None if refused is None else refused[0] or "no reason given",
        )


def _faults(
    connection: psycopg.Connection[Any], minutes: pl.DataFrame, margin_s: int
) -> pl.DataFrame:
    if minutes.is_empty():
        return faults_frame([], EPOCH, margin_s)
    first, end, last = minutes["start"][0], minutes["end"][0], minutes["end"][-1]
    period = Period(first, last, int((end - first).total_seconds()))
    return faults_frame(read_faults(connection, period, margin_s), last, margin_s)


def _answer(
    database_url: str, model: str, uri: str, settings: RetrainSettings, margin_s: int
) -> Answer:
    aliases = shop_registry.aliases(model, uri=uri)
    champion = aliases.get(shop_registry.CHAMPION)
    version = aliases.get(shop_registry.CHALLENGER)
    if version is None:
        return Answer(model, "none", "no challenger", champion_version=champion)
    if champion is None:
        return Answer(model, "waiting", "there is no champion to judge beside", version)
    tags = shop_registry.version_tags(model, version, uri=uri)
    if champion == version:  # an earlier run was cut short, or a person moved the alias
        why = tags.get("shadow_why", "it was made the champion by hand")
        return Answer(model, "promoted", why, version, champion)
    trial = read_trial(database_url, model, version, tags["sha256"], champion, margin_s)
    return judge(trial, model, version, champion, settings)


def promote(
    database_url: str,
    *,
    uri: str,
    settings: RetrainSettings | None = None,
    margin_s: int = DEFAULT_MARGIN_S,
    dry_run: bool = False,
) -> list[Answer]:
    """Decides about each model's challenger, and does it unless `dry_run`."""
    answers = []
    with nullcontext() if dry_run else alone(database_url):
        for model in (WINDOWS, TRACES):
            answer = _answer(database_url, model, uri, settings or RetrainSettings(), margin_s)
            answers.append(answer)
            if not dry_run:
                carry_out(answer, database_url, uri=uri)
    return answers


def carry_out(answer: Answer, database_url: str, *, uri: str) -> None:
    """Moves the aliases, tags the version and stores the event, if anything was decided."""
    version, kind = answer.version, answer.state
    if version is None or kind == "none" or kind == "waiting":
        return
    sha256 = shop_registry.version_tags(answer.model, version, uri=uri).get("sha256")
    previous = answer.champion_version if kind == "promoted" else None
    tags = {**answer.tags, "shadow_decision": kind, "shadow_why": answer.why}
    with told(
        database_url, answer.model, kind, version,
        sha256=sha256, previous=None if previous == version else previous, detail=answer.why,
    ):  # fmt: skip
        shop_registry.settle(answer.model, version, tags, promoted=kind == "promoted", uri=uri)
