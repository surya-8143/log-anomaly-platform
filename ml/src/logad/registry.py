"""The model registry: register the exported models and name the champion and challenger.

ADR 0011. The registered model ``hdfs_v1_detector`` has one version per distinct
ONNX file. Two aliases point at versions:

- ``champion``: what the detector service runs (``models:/hdfs_v1_detector@champion``);
- ``challenger``: the runner-up, kept ready and compared against the champion.

The champion is the unsupervised model with the highest **validation** AP, the
development metric since Phase 1. Test numbers are recorded with each version
for information, but never used to choose (ADR 0005).

Registering the same file again reuses its version (found by the file's SHA-256)
and refreshes its tags, so ``task ml:register`` can be re-run safely.

ONNX files come from two places: the export stage (PCA, DeepLog) and the import of
a model trained elsewhere (LogBERT-lite, ADR 0013). Every file needs proof that
ONNX Runtime gives the original model's answers before it is registered: a passed
entry in the export's parity report, or an ``import.json`` beside it that names
the file's SHA-256 (``require_parity``).
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from logad.runtime import Detector, load_detector
from logad.tracking import git_commit

log = logging.getLogger(__name__)

REGISTERED_MODEL = "hdfs_v1_detector"
EXPERIMENT = "hdfs_v1_registry"  # registration runs, kept apart from the pipeline runs
CHAMPION = "champion"
CHALLENGER = "challenger"
ARTIFACT_PATH = "model"
DESCRIPTION = (
    "HDFS_v1 block-session anomaly detector, as ONNX files for ONNX Runtime "
    "(logad.runtime.load_detector). Use the alias: models:/hdfs_v1_detector@champion. "
    "Alert when score >= the version's `threshold` tag. Model card: docs/model-card.md."
)


@dataclass(frozen=True)
class Candidate:
    """An exported model and its numbers from the evaluation."""

    model: str
    title: str
    onnx_path: Path
    val_average_precision: float
    val_f1: float
    threshold: float  # chosen on validation: best F1 (ADR 0005)
    test_average_precision: float  # reported, never used to choose
    test_f1: float
    trained_on: str = "CPU"  # from the evaluation's cost table, when it has one


def _onnx_file(model: str, onnx_dirs: Sequence[Path]) -> Path | None:
    """The model's ONNX file in the first folder that has one."""
    return next((d / f"{model}.onnx" for d in onnx_dirs if (d / f"{model}.onnx").is_file()), None)


def candidates(evaluation: Mapping[str, Any], onnx_dirs: Sequence[Path]) -> list[Candidate]:
    """The unsupervised models that have an ONNX file, in evaluation order.

    A supervised model needs labels that the live system does not have, so it is
    never a candidate, even if a file for it exists.
    """
    trained = {c["model"]: c.get("trained_on", "CPU") for c in evaluation.get("costs", [])}
    found = []
    for m in evaluation["models"]:
        path = _onnx_file(m["model"], onnx_dirs)
        if m.get("supervised") or path is None:
            continue
        found.append(
            Candidate(
                model=m["model"],
                title=m["title"],
                onnx_path=path,
                val_average_precision=float(m["val_average_precision"]),
                val_f1=float(m["val"]["f1"]),
                threshold=float(m["val"]["threshold"]),
                test_average_precision=float(m["test_average_precision"]),
                test_f1=float(m["test"]["f1"]),
                trained_on=trained.get(m["model"], "CPU"),
            )
        )
    return found


def choose_aliases(found: Sequence[Candidate]) -> dict[str, Candidate]:
    """Champion: the highest validation AP; challenger: the next. Validation numbers only."""
    if not found:
        raise ValueError("no exported unsupervised model to register; run the pipeline first")
    ranked = sorted(found, key=lambda c: c.val_average_precision, reverse=True)
    aliases = {CHAMPION: ranked[0]}
    if len(ranked) > 1:
        aliases[CHALLENGER] = ranked[1]
    return aliases


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def version_tags(candidate: Candidate, digest: str) -> dict[str, str]:
    """What a service, or a person, needs to know about a version."""
    return {
        "model": candidate.model,
        "title": candidate.title,
        "dataset": "hdfs_v1",
        "format": "onnx",
        "sha256": digest,
        "threshold": f"{candidate.threshold:.6g}",
        "alert_rule": "score >= threshold",
        "threshold_from": "best F1 on the validation split",
        "val_average_precision": f"{candidate.val_average_precision:.4f}",
        "val_f1": f"{candidate.val_f1:.4f}",
        "test_average_precision": f"{candidate.test_average_precision:.4f}",
        "test_f1": f"{candidate.test_f1:.4f}",
        "trained_on": candidate.trained_on,
        "git_commit": git_commit() or "unknown",
    }


def register(
    found: Sequence[Candidate],
    *,
    uri: str,
    model_card: Path | None = None,
) -> dict[str, int]:
    """Register every candidate, point the aliases, return {alias: version}.

    A file already registered (same SHA-256) keeps its version; its tags are refreshed.
    """
    import mlflow
    from mlflow import MlflowClient
    from mlflow.exceptions import MlflowException

    client = MlflowClient(tracking_uri=uri, registry_uri=uri)
    try:
        client.get_registered_model(REGISTERED_MODEL)
    except MlflowException:
        client.create_registered_model(REGISTERED_MODEL, description=DESCRIPTION)

    mlflow.set_tracking_uri(uri)
    mlflow.set_registry_uri(uri)
    mlflow.set_experiment(EXPERIMENT)
    versions: dict[str, int] = {}
    for candidate in found:
        digest = sha256(candidate.onnx_path)
        tags = version_tags(candidate, digest)
        existing = client.search_model_versions(
            f"name='{REGISTERED_MODEL}' and tags.sha256='{digest}'"
        )
        if existing:
            version = min(int(v.version) for v in existing)
            for key, value in tags.items():
                client.set_model_version_tag(REGISTERED_MODEL, str(version), key, value)
            log.info(
                "%s: already registered as version %d; tags refreshed", candidate.model, version
            )
        else:
            with mlflow.start_run(run_name=f"register {candidate.model}") as run:
                mlflow.set_tags(tags)
                mlflow.log_artifact(str(candidate.onnx_path), artifact_path=ARTIFACT_PATH)
                if model_card is not None:
                    mlflow.log_artifact(str(model_card))
            created = client.create_model_version(
                REGISTERED_MODEL,
                f"runs:/{run.info.run_id}/{ARTIFACT_PATH}",
                run_id=run.info.run_id,
                tags=tags,
                description=f"{candidate.title}, ONNX. Alert when score >= {tags['threshold']}.",
            )
            version = int(created.version)
            log.info("%s: registered as version %d", candidate.model, version)
        versions[candidate.model] = version

    chosen = choose_aliases(found)
    for alias in (CHAMPION, CHALLENGER):
        if alias in chosen:
            client.set_registered_model_alias(
                REGISTERED_MODEL, alias, str(versions[chosen[alias].model])
            )
        else:
            with contextlib.suppress(MlflowException):  # there was none
                client.delete_registered_model_alias(REGISTERED_MODEL, alias)
    return {alias: versions[c.model] for alias, c in chosen.items()}


@dataclass(frozen=True)
class Fetched:
    """A registered model, downloaded and loaded."""

    version: int
    tags: dict[str, str]
    path: Path
    detector: Detector

    @property
    def threshold(self) -> float:
        return float(self.tags["threshold"])


def fetch(alias: str, dest: Path, *, uri: str) -> Fetched:
    """Download the version an alias points at, and load it with ONNX Runtime."""
    import mlflow
    from mlflow import MlflowClient

    client = MlflowClient(tracking_uri=uri, registry_uri=uri)
    version = client.get_model_version_by_alias(REGISTERED_MODEL, alias)
    mlflow.set_tracking_uri(uri)
    mlflow.set_registry_uri(uri)
    folder = Path(
        mlflow.artifacts.download_artifacts(
            f"models:/{REGISTERED_MODEL}@{alias}", dst_path=str(dest), tracking_uri=uri
        )
    )
    model = version.tags["model"]
    path = folder / f"{model}.onnx"
    if sha256(path) != version.tags["sha256"]:
        raise ValueError(
            f"{path}: checksum does not match the registered version {version.version}"
        )
    return Fetched(int(version.version), dict(version.tags), path, load_detector(path))


def summary(versions: Mapping[str, int], found: Sequence[Candidate]) -> str:
    """One line per alias, for the command line."""
    chosen = choose_aliases(found)
    lines = []
    for alias, version in versions.items():
        c = chosen[alias]
        lines.append(
            f"{alias:<10} -> version {version}: {c.title} (val AP {c.val_average_precision:.4f},"
            f" threshold {c.threshold:.4g})"
        )
    return "\n".join(lines)


def _imported(onnx_path: Path) -> bool:
    """True if an import (ADR 0013) checked exactly this file: same SHA-256."""
    record_path = onnx_path.with_name("import.json")
    if not record_path.is_file():
        return False
    record = json.loads(record_path.read_text(encoding="utf-8"))
    return bool(record.get("onnx_sha256") == sha256(onnx_path))


def require_parity(report_path: Path, found: Sequence[Candidate] = ()) -> None:
    """Refuse to register a file whose ONNX check did not pass, never ran, or was another file.

    Every entry of the export's report must have passed. Each candidate needs its own
    proof: a passed entry in that report (exported here), or an ``import.json`` for
    this very file (trained elsewhere and checked on import).
    """
    if not report_path.is_file():
        raise ValueError(f"{report_path} is missing: run the export (task ml:repro) first")
    report = json.loads(report_path.read_text(encoding="utf-8"))
    failed = sorted(name for name, result in report.items() if not result.get("passed"))
    if failed:
        raise ValueError(f"ONNX parity failed for {failed} ({report_path}); not registering")
    unproven = sorted(
        c.model for c in found if c.model not in report and not _imported(c.onnx_path)
    )
    if unproven:
        raise ValueError(
            f"no ONNX check for {unproven}: not in {report_path.name}, and no import.json"
            " that matches the file (run `task ml:import-external` again)"
        )


def load_evaluation(path: Path) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return data
