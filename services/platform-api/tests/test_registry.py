"""Reading MLflow's registry (registry.py): every model with its aliases and versions,
across MLflow's pages, and a RegistryError for any answer that cannot be used."""

from collections.abc import Iterator
from datetime import UTC, datetime

import httpx
import pytest

from api_testing import FakeMlflow, model_version, registered_model
from platform_api.registry import Registry, RegistryError

SHA = {"sha256": "ad41d2e2"}


@pytest.fixture
def mlflow() -> FakeMlflow:
    return FakeMlflow()


@pytest.fixture
def registry(mlflow: FakeMlflow) -> Iterator[Registry]:
    registry = Registry("http://mlflow.test", transport=mlflow.transport())
    yield registry
    registry.close()


def test_models_come_by_name_with_their_aliases_and_versions_newest_first(
    mlflow: FakeMlflow, registry: Registry
) -> None:
    mlflow.models = [
        registered_model("shop_windows", {"champion": 2}),
        registered_model("hdfs_v1_detector", {"champion": 3, "challenger": 1}),
        registered_model("unused"),
    ]
    mlflow.versions = [
        model_version("shop_windows", 1, SHA),
        model_version("hdfs_v1_detector", 3, {"val_f1": "0.9827"}),
        model_version("shop_windows", 2, SHA, created_ms=1797808965507),
        model_version("hdfs_v1_detector", 1, {}),
    ]

    models = registry.models()

    assert [model.name for model in models] == ["hdfs_v1_detector", "shop_windows", "unused"]
    hdfs, shop, unused = models
    assert hdfs.aliases == {"champion": 3, "challenger": 1}
    assert [version.version for version in hdfs.versions] == [3, 1]
    assert hdfs.versions[0].tags == {"val_f1": "0.9827"}
    assert [version.version for version in shop.versions] == [2, 1]
    assert shop.versions[0].created_at == datetime(2026, 12, 20, 23, 22, 45, 507000, UTC)
    assert shop.versions[0].run_id == "run2"
    assert (unused.aliases, unused.versions) == ({}, [])


def test_every_page_mlflow_gives_is_read(mlflow: FakeMlflow, registry: Registry) -> None:
    mlflow.page = 2
    mlflow.models = [registered_model(f"m{n}") for n in range(5)]
    mlflow.versions = [model_version("m0", n, SHA) for n in range(1, 6)]

    models = registry.models()

    assert [model.name for model in models] == ["m0", "m1", "m2", "m3", "m4"]
    assert [version.version for version in models[0].versions] == [5, 4, 3, 2, 1]
    assert len(mlflow.calls) == 6  # three pages of each


def test_mlflow_down_is_a_registry_error(mlflow: FakeMlflow, registry: Registry) -> None:
    mlflow.down = True
    with pytest.raises(RegistryError, match="connection refused"):
        registry.models()


@pytest.mark.parametrize("status", [404, 500, 503])
def test_an_error_answer_is_a_registry_error(
    mlflow: FakeMlflow, registry: Registry, status: int
) -> None:
    mlflow.status = status
    with pytest.raises(RegistryError, match=str(status)):
        registry.models()


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(200, text="<html>a proxy's page</html>"),
        httpx.Response(200, json=["not", "an", "object"]),
        httpx.Response(200, json={"model_versions": [{"name": "m"}]}),  # no version
        httpx.Response(200, json={"model_versions": [{"name": "m", "version": "one"}]}),
    ],
)
def test_an_answer_that_cannot_be_read_is_a_registry_error(answer: httpx.Response) -> None:
    registry = Registry("http://mlflow.test", transport=httpx.MockTransport(lambda _: answer))
    with pytest.raises(RegistryError):
        registry.models()
    registry.close()


def test_a_registry_that_never_stops_paging_is_a_registry_error() -> None:
    def endless(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"model_versions": [], "next_page_token": "again"})

    registry = Registry("http://mlflow.test", transport=httpx.MockTransport(endless))
    with pytest.raises(RegistryError, match="more than 20 pages"):
        registry.models()
    registry.close()
