"""The shop's live models in MLflow: one registered version is one folder of files.

Each model (ADR 0033: ``shop_windows``; ADR 0034: ``shop_traces``) writes a folder
with a manifest the detector reads, and registers it here:

- the whole folder is logged by one run of the experiment ``shop_registry``, and
  becomes a version of the registered model;
- the same files again (the same manifest, by its sha256 tag) keep their version, and
  only its tags are refreshed;
- the alias ``champion`` points at the version the detector runs. What a person registers
  (``task ml:register-shop``) becomes it at once. What the retraining makes (ADR 0105) has
  to win against it first, and gets the alias ``challenger``, or none;
- a challenger then judges beside the champion in the detector, and becomes the champion or
  not (:func:`settle`, ADR 0106).
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from pathlib import Path

log = logging.getLogger(__name__)

EXPERIMENT = "shop_registry"
CHAMPION = "champion"
CHALLENGER = "challenger"
ARTIFACT_PATH = "model"


def register_folder(
    model_dir: Path,
    *,
    name: str,
    description: str,
    tags: Mapping[str, str],
    version_description: str,
    uri: str,
    alias: str | None = CHAMPION,
) -> int:
    """Register `model_dir` as a version of `name` (tagged `tags`, which must hold the
    manifest's ``sha256``) and point `alias` at it, if any. Returns the version number."""
    import mlflow
    from mlflow import MlflowClient
    from mlflow.exceptions import MlflowException

    client = MlflowClient(tracking_uri=uri, registry_uri=uri)
    try:
        client.get_registered_model(name)
    except MlflowException:
        client.create_registered_model(name, description=description)
    existing = client.search_model_versions(f"name='{name}' and tags.sha256='{tags['sha256']}'")
    if existing:
        version = min(int(v.version) for v in existing)
        for key, value in tags.items():
            client.set_model_version_tag(name, str(version), key, value)
        log.info("already registered as version %d; tags refreshed", version)
    else:
        mlflow.set_tracking_uri(uri)
        mlflow.set_registry_uri(uri)
        mlflow.set_experiment(EXPERIMENT)
        with mlflow.start_run(run_name=f"register {name}") as run:
            mlflow.set_tags(dict(tags))
            mlflow.log_artifacts(str(model_dir), artifact_path=ARTIFACT_PATH)
        created = client.create_model_version(
            name,
            f"runs:/{run.info.run_id}/{ARTIFACT_PATH}",
            run_id=run.info.run_id,
            tags=dict(tags),
            description=version_description,
        )
        version = int(created.version)
        log.info("registered as version %d", version)
    if alias is not None:
        client.set_registered_model_alias(name, alias, str(version))
    return version


def aliases(name: str, *, uri: str) -> dict[str, int]:
    """The versions that a model's aliases point at; none if the model is not registered."""
    from mlflow import MlflowClient
    from mlflow.exceptions import MlflowException

    client = MlflowClient(tracking_uri=uri, registry_uri=uri)
    try:
        found = client.get_registered_model(name).aliases
    except MlflowException as error:
        if error.error_code != "RESOURCE_DOES_NOT_EXIST":
            raise
        return {}
    return {alias: int(version) for alias, version in found.items()}


def version_tags(name: str, version: int, *, uri: str) -> dict[str, str]:
    from mlflow import MlflowClient

    client = MlflowClient(tracking_uri=uri, registry_uri=uri)
    return dict(client.get_model_version(name, str(version)).tags)


def tag_version(name: str, version: int, tags: Mapping[str, str], *, uri: str) -> None:
    from mlflow import MlflowClient

    client = MlflowClient(tracking_uri=uri, registry_uri=uri)
    for key, value in tags.items():
        client.set_model_version_tag(name, str(version), key, value)


def settle(name: str, version: int, tags: Mapping[str, str], *, promoted: bool, uri: str) -> None:
    """Ends the trial of the challenger `version`: with `promoted` it is the champion from now
    on. The alias ``challenger`` goes last: cut short before that, it can be done again."""
    from mlflow import MlflowClient

    tag_version(name, version, tags, uri=uri)
    client = MlflowClient(tracking_uri=uri, registry_uri=uri)
    if promoted:
        client.set_registered_model_alias(name, CHAMPION, str(version))
    client.delete_registered_model_alias(name, CHALLENGER)


def download(name: str, alias: str, dest: Path, *, uri: str) -> tuple[int, dict[str, str], Path]:
    """The version `alias` points at: its number, its tags, and its folder, downloaded
    into `dest`. The caller checks the files against the tags."""
    import mlflow
    from mlflow import MlflowClient

    client = MlflowClient(tracking_uri=uri, registry_uri=uri)
    version = client.get_model_version_by_alias(name, alias)
    # From the version's run: a models:/ URI would be resolved by MLflow's global
    # registry URI, which this process may never have set.
    folder = Path(
        mlflow.artifacts.download_artifacts(
            run_id=version.run_id, artifact_path=ARTIFACT_PATH, dst_path=str(dest), tracking_uri=uri
        )
    )
    return int(version.version), dict(version.tags), folder
