"""Tests for the model registry: candidates, the champion rule, registering and fetching.

They use MLflow's file store (which has a registry) and small, real PCA ONNX files.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import mlflow
import numpy as np
import pytest

onnx = pytest.importorskip("onnx")

from logad import registry  # noqa: E402 (after the onnx check)
from logad.cli import main  # noqa: E402
from logad.export import pca_graph  # noqa: E402
from logad.files import sha256  # noqa: E402
from logad.models.pca import PCAResidual  # noqa: E402
from logad.runtime import PCARuntime  # noqa: E402

FEATURES = ["T1", "T2", "T3", "OOV"]


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    """A local MLflow store in a temp folder (MLflow 3 refuses one unless allowed)."""
    monkeypatch.setenv("MLFLOW_ALLOW_FILE_STORE", "true")
    monkeypatch.setenv("MLFLOW_DISABLE_TELEMETRY", "true")
    return (tmp_path / "mlruns").as_uri()


def _model_entry(
    name: str, val_ap: float, test_f1: float, supervised: bool = False
) -> dict[str, Any]:
    return {
        "model": name,
        "title": name.upper(),
        "supervised": supervised,
        "val_average_precision": val_ap,
        "test_average_precision": 0.5,
        "val": {"f1": 0.8, "threshold": 2.5},
        "test": {"f1": test_f1, "threshold": 2.5},
    }


@pytest.fixture
def onnx_dir(tmp_path: Path) -> Path:
    """Two different PCA files, named as two candidate models, plus a reference model's file."""
    folder = tmp_path / "onnx"
    folder.mkdir()
    rng = np.random.default_rng(0)
    x = rng.poisson([3, 3, 1, 0], size=(200, 4)).astype(np.float64)
    for name, variance in (("alpha", 0.6), ("beta", 0.9), ("ref", 0.9)):
        onnx.save(
            pca_graph(PCAResidual(variance=variance).fit(x), FEATURES), folder / f"{name}.onnx"
        )
    return folder


def _evaluation(alpha_ap: float = 0.9, beta_ap: float = 0.8) -> dict[str, Any]:
    return {
        "models": [
            _model_entry("alpha", alpha_ap, test_f1=0.5),
            _model_entry("beta", beta_ap, test_f1=0.99),  # better on test: must not matter
            _model_entry("ref", 0.99, test_f1=0.99, supervised=True),
            _model_entry("no_file", 0.95, test_f1=0.9),
        ]
    }


# ---------------------------------------------------------------- choosing


def test_candidates_are_unsupervised_models_with_an_onnx_file(onnx_dir: Path) -> None:
    found = registry.candidates(_evaluation(), [onnx_dir])

    assert [c.model for c in found] == ["alpha", "beta"]
    assert found[0].threshold == 2.5
    assert found[0].onnx_path == onnx_dir / "alpha.onnx"


def test_the_champion_has_the_best_validation_ap_whatever_the_test_says(onnx_dir: Path) -> None:
    aliases = registry.choose_aliases(registry.candidates(_evaluation(), [onnx_dir]))

    assert aliases["champion"].model == "alpha"  # val AP 0.9, test F1 only 0.5
    assert aliases["challenger"].model == "beta"  # val AP 0.8, test F1 0.99


def test_one_candidate_means_no_challenger_and_none_is_an_error(onnx_dir: Path) -> None:
    found = registry.candidates(_evaluation(), [onnx_dir])

    assert set(registry.choose_aliases(found[:1])) == {"champion"}
    with pytest.raises(ValueError, match="no exported"):
        registry.choose_aliases([])


def test_registration_needs_a_passed_parity_check(tmp_path: Path) -> None:
    report = tmp_path / "parity.json"
    with pytest.raises(ValueError, match="missing"):
        registry.require_parity(report)

    report.write_text(json.dumps({"pca": {"passed": True}, "deeplog": {"passed": False}}))
    with pytest.raises(ValueError, match="deeplog"):
        registry.require_parity(report)

    report.write_text(json.dumps({"pca": {"passed": True}}))
    registry.require_parity(report)  # no error


def test_candidates_are_found_in_any_folder_and_the_first_one_wins(
    onnx_dir: Path, tmp_path: Path
) -> None:
    imported = tmp_path / "imported"
    imported.mkdir()
    (imported / "beta.onnx").write_bytes(b"another file")
    (imported / "no_file.onnx").write_bytes((onnx_dir / "alpha.onnx").read_bytes())

    found = {c.model: c.onnx_path for c in registry.candidates(_evaluation(), [onnx_dir, imported])}

    assert found == {
        "alpha": onnx_dir / "alpha.onnx",
        "beta": onnx_dir / "beta.onnx",  # the first folder wins
        "no_file": imported / "no_file.onnx",  # only in the second folder
    }


def test_where_a_model_was_trained_comes_from_the_cost_table(onnx_dir: Path) -> None:
    evaluation = {**_evaluation(), "costs": [{"model": "beta", "trained_on": "GPU (Tesla T4)"}]}

    found = {c.model: c for c in registry.candidates(evaluation, [onnx_dir])}

    assert found["beta"].trained_on == "GPU (Tesla T4)"
    assert found["alpha"].trained_on == "CPU"  # not in the table: the local stages
    assert registry.version_tags(found["beta"], "x")["trained_on"] == "GPU (Tesla T4)"


def test_every_candidate_needs_its_own_onnx_check(onnx_dir: Path, tmp_path: Path) -> None:
    report = tmp_path / "parity.json"
    report.write_text(json.dumps({"alpha": {"passed": True}}))
    found = registry.candidates(_evaluation(), [onnx_dir])  # alpha and beta

    with pytest.raises(ValueError, match=r"no ONNX check for \['beta'\]"):
        registry.require_parity(report, found)


def test_an_import_record_proves_only_the_file_it_checked(onnx_dir: Path, tmp_path: Path) -> None:
    report = tmp_path / "parity.json"
    report.write_text(json.dumps({"alpha": {"passed": True}}))
    found = registry.candidates(_evaluation(), [onnx_dir])
    record = onnx_dir / "import.json"

    record.write_text(json.dumps({"onnx_sha256": sha256(onnx_dir / "beta.onnx")}))
    registry.require_parity(report, found)  # beta was checked on import: no error

    record.write_text(json.dumps({"onnx_sha256": "0" * 64}))  # the file changed since
    with pytest.raises(ValueError, match="beta"):
        registry.require_parity(report, found)


# ---------------------------------------------------------------- registering


def test_register_creates_versions_with_tags_and_points_the_aliases(
    store: str, onnx_dir: Path
) -> None:
    found = registry.candidates(_evaluation(), [onnx_dir])

    aliases = registry.register(found, uri=store)

    client = mlflow.MlflowClient(store, store)
    champion = client.get_model_version_by_alias(registry.REGISTERED_MODEL, "champion")
    challenger = client.get_model_version_by_alias(registry.REGISTERED_MODEL, "challenger")
    assert aliases == {"champion": int(champion.version), "challenger": int(challenger.version)}
    assert champion.tags["model"] == "alpha"
    assert champion.tags["threshold"] == "2.5"
    assert champion.tags["alert_rule"] == "score >= threshold"
    assert champion.tags["sha256"] == sha256(onnx_dir / "alpha.onnx")
    assert challenger.tags["model"] == "beta"


def test_registering_the_same_files_again_reuses_their_versions(store: str, onnx_dir: Path) -> None:
    first = registry.register(registry.candidates(_evaluation(), [onnx_dir]), uri=store)
    # New evaluation numbers, same files: beta now has the better validation AP.
    second = registry.register(registry.candidates(_evaluation(0.7, 0.8), [onnx_dir]), uri=store)

    client = mlflow.MlflowClient(store, store)
    versions = client.search_model_versions(f"name='{registry.REGISTERED_MODEL}'")
    assert len(versions) == 2  # no new versions
    assert second == {"champion": first["challenger"], "challenger": first["champion"]}
    alpha = client.get_model_version(registry.REGISTERED_MODEL, str(first["champion"]))
    assert alpha.tags["val_average_precision"] == "0.7000"  # tags refreshed


def test_a_lone_candidate_removes_an_old_challenger_alias(store: str, onnx_dir: Path) -> None:
    found = registry.candidates(_evaluation(), [onnx_dir])
    registry.register(found, uri=store)

    registry.register(found[:1], uri=store)

    model = mlflow.MlflowClient(store, store).get_registered_model(registry.REGISTERED_MODEL)
    assert set(model.aliases) == {"champion"}


# ---------------------------------------------------------------- fetching


def test_fetch_downloads_checks_and_loads_the_champion(
    store: str, onnx_dir: Path, tmp_path: Path
) -> None:
    registry.register(registry.candidates(_evaluation(), [onnx_dir]), uri=store)

    got = registry.fetch("champion", tmp_path / "download", uri=store)

    assert got.tags["model"] == "alpha"
    assert got.threshold == 2.5
    assert got.path.read_bytes() == (onnx_dir / "alpha.onnx").read_bytes()
    sessions = [[1, 1, 2], [3, 3, 3, 3, 7]]
    np.testing.assert_array_equal(
        got.detector.score(sessions), PCARuntime(onnx_dir / "alpha.onnx").score(sessions)
    )


def test_a_file_that_does_not_match_its_checksum_is_refused(
    store: str, onnx_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry.register(registry.candidates(_evaluation(), [onnx_dir]), uri=store)
    monkeypatch.setattr(registry, "sha256", lambda path: "0" * 64)  # as if the download changed

    with pytest.raises(ValueError, match="checksum"):
        registry.fetch("champion", tmp_path / "download", uri=store)


# ---------------------------------------------------------------- command line


def test_register_and_fetch_from_the_command_line(
    store: str, onnx_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    monkeypatch.setenv("MLFLOW_TRACKING_URI", store)
    (tmp_path / "evaluation.json").write_text(json.dumps(_evaluation()), encoding="utf-8")
    checked = {"alpha": {"passed": True}, "beta": {"passed": True}}
    (tmp_path / "parity.json").write_text(json.dumps(checked), encoding="utf-8")
    card = tmp_path / "card.md"
    card.write_text("# card\n", encoding="utf-8")

    assert (
        main(
            [
                "register",
                f"--evaluation={tmp_path / 'evaluation.json'}",
                f"--onnx-dir={onnx_dir}",
                f"--parity={tmp_path / 'parity.json'}",
                f"--model-card={card}",
            ]
        )
        == 0
    )
    assert main(["fetch-model", "--alias=challenger", f"--dest={tmp_path / 'dl'}"]) == 0

    out = capsys.readouterr().out
    assert "champion   -> version" in out
    assert "challenger: version" in out
    assert "alert when score >= 2.5" in out


def test_the_commands_need_a_tracking_server(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MLFLOW_TRACKING_URI", raising=False)

    assert main(["register"]) == 1
