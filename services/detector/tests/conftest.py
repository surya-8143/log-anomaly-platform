"""Fixtures shared by the detector's tests."""

from __future__ import annotations

import pytest

from detector_testing import Trained, train


@pytest.fixture(scope="session")
def trained(tmp_path_factory: pytest.TempPathFactory) -> Trained:
    """Real model folders, trained by logad (it needs the ml[train] extra: PyTorch, onnx)."""
    pytest.importorskip("torch")
    pytest.importorskip("onnx")
    return train(tmp_path_factory.mktemp("models"))
