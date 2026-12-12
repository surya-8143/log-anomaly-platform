"""Tests for the dataset downloader, run against a throwaway local HTTP server."""

from __future__ import annotations

import dataclasses
import threading
import zipfile
from collections.abc import Iterator
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from logad.cli import main
from logad.datasets import Dataset, DatasetError, download, extract, fetch, file_md5


class _CountingHandler(SimpleHTTPRequestHandler):
    """Serves files from a folder and counts the requests, so tests can assert caching."""

    requests = 0

    def do_GET(self) -> None:
        type(self).requests += 1
        super().do_GET()

    def log_message(self, format: str, *args: Any) -> None:
        pass  # keep test output quiet


@pytest.fixture
def server_dir(tmp_path: Path) -> Iterator[tuple[Path, str]]:
    """A local HTTP server serving ``tmp_path/served``. Yields (folder, base URL)."""
    served = tmp_path / "served"
    served.mkdir()
    _CountingHandler.requests = 0
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), partial(_CountingHandler, directory=served))
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield served, f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    httpd.server_close()


@pytest.fixture
def dataset(server_dir: tuple[Path, str]) -> Dataset:
    """A tiny zip shaped like HDFS_v1, published on the local server."""
    served, base_url = server_dir
    archive = served / "Tiny_v1.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("HDFS.log", "081109 203615 148 INFO dfs.DataNode: hello blk_1\n")
        zf.writestr("preprocessed/anomaly_label.csv", "BlockId,Label\nblk_1,Normal\n")
    return Dataset(
        name="tiny_v1",
        url=f"{base_url}/Tiny_v1.zip",
        archive="Tiny_v1.zip",
        size=archive.stat().st_size,
        md5=file_md5(archive),
        required_files=("HDFS.log", "preprocessed/anomaly_label.csv"),
    )


def test_fetch_downloads_verifies_and_unpacks(dataset: Dataset, tmp_path: Path) -> None:
    raw = tmp_path / "raw"

    folder = fetch(dataset, raw)

    assert folder == raw / "Tiny_v1"
    assert (folder / "HDFS.log").read_text().startswith("081109")
    assert (folder / "preprocessed" / "anomaly_label.csv").is_file()
    assert not list(raw.glob("*.part")), "the partial file is renamed after verification"
    assert not (raw / "Tiny_v1.tmp").exists(), "the staging folder is renamed when complete"


def test_fetch_twice_downloads_once(dataset: Dataset, tmp_path: Path) -> None:
    fetch(dataset, tmp_path / "raw")
    fetch(dataset, tmp_path / "raw")

    assert _CountingHandler.requests == 1


def test_checksum_mismatch_raises_and_keeps_nothing(dataset: Dataset, tmp_path: Path) -> None:
    wrong = dataclasses.replace(dataset, md5="0" * 32)
    raw = tmp_path / "raw"

    with pytest.raises(DatasetError, match="md5"):
        download(wrong, raw)

    assert list(raw.iterdir()) == []


def test_size_mismatch_raises(dataset: Dataset, tmp_path: Path) -> None:
    wrong = dataclasses.replace(dataset, size=dataset.size + 1)

    with pytest.raises(DatasetError, match="size"):
        download(wrong, tmp_path / "raw")


def test_corrupt_existing_archive_is_downloaded_again(dataset: Dataset, tmp_path: Path) -> None:
    raw = tmp_path / "raw"
    raw.mkdir()
    (raw / dataset.archive).write_bytes(b"truncated")

    path = download(dataset, raw)

    assert file_md5(path) == dataset.md5
    assert _CountingHandler.requests == 1


def test_non_http_url_is_refused(dataset: Dataset, tmp_path: Path) -> None:
    local = dataclasses.replace(dataset, url="file:///etc/passwd")

    with pytest.raises(DatasetError, match="non-HTTP"):
        download(local, tmp_path / "raw")


def test_extract_rejects_zip_slip(tmp_path: Path) -> None:
    archive = tmp_path / "evil.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("../outside.txt", "should never be written")

    with pytest.raises(DatasetError, match="unsafe path"):
        extract(archive, tmp_path / "out")

    assert not (tmp_path / "outside.txt").exists()


def test_missing_required_file_raises(dataset: Dataset, tmp_path: Path) -> None:
    needs_more = dataclasses.replace(dataset, required_files=("HDFS.log", "not_in_zip.csv"))

    with pytest.raises(DatasetError, match=r"not_in_zip\.csv"):
        fetch(needs_more, tmp_path / "raw")


def test_cli_download(
    dataset: Dataset,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr("logad.cli.DATASETS", {"tiny_v1": dataset})

    exit_code = main(["download", "tiny_v1", "--raw-dir", str(tmp_path / "raw")])

    assert exit_code == 0
    assert capsys.readouterr().out.strip() == str(tmp_path / "raw" / "Tiny_v1")
