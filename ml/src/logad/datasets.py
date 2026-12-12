"""Download, verify and unpack the public benchmark datasets.

Every dataset is pinned by its exact byte size and published checksum, so the
pipeline always trains on the same bytes or fails loudly.
"""

from __future__ import annotations

import hashlib
import logging
import shutil
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO
from urllib.parse import urlparse
from urllib.request import Request, urlopen

log = logging.getLogger(__name__)

CHUNK_SIZE = 1024 * 1024  # read and hash in 1 MiB pieces, so memory use stays flat
USER_AGENT = "logad-downloader/0.1"
TIMEOUT_SECONDS = 60


class DatasetError(RuntimeError):
    """A download or archive failed verification."""


@dataclass(frozen=True)
class Dataset:
    """A dataset published as a single zip archive."""

    name: str
    url: str
    archive: str  # file name of the downloaded zip
    size: int  # bytes, as published
    md5: str  # checksum, as published
    required_files: tuple[str, ...]  # must exist after unpacking (relative paths)

    @property
    def folder(self) -> str:
        """Folder name the archive is unpacked into, e.g. ``HDFS_v1``."""
        return Path(self.archive).stem


DATASETS: dict[str, Dataset] = {
    "hdfs_v1": Dataset(
        name="hdfs_v1",
        # Loghub, Zenodo record 8196385 (DOI 10.5281/zenodo.8196385), CC BY 4.0.
        url="https://zenodo.org/records/8196385/files/HDFS_v1.zip?download=1",
        archive="HDFS_v1.zip",
        size=186_645_559,
        md5="76a24b4d9a6164d543fb275f89773260",
        required_files=("HDFS.log", "preprocessed/anomaly_label.csv"),
    ),
}


def file_md5(path: Path) -> str:
    """MD5 of a file, read in chunks. MD5 checks integrity here, not security."""
    digest = hashlib.md5(usedforsecurity=False)
    with path.open("rb") as f:
        while chunk := f.read(CHUNK_SIZE):
            digest.update(chunk)
    return digest.hexdigest()


def verify_archive(path: Path, dataset: Dataset) -> None:
    """Raise DatasetError unless the file has the published size and checksum."""
    size = path.stat().st_size
    if size != dataset.size:
        raise DatasetError(f"{path.name}: size {size:,} B, expected {dataset.size:,} B")
    md5 = file_md5(path)
    if md5 != dataset.md5:
        raise DatasetError(f"{path.name}: md5 {md5}, expected {dataset.md5}")


def _copy_with_progress(source: BinaryIO, target: BinaryIO, total: int) -> None:
    copied, next_report = 0, 0.1
    while chunk := source.read(CHUNK_SIZE):
        target.write(chunk)
        copied += len(chunk)
        if total and copied / total >= next_report:
            log.info("downloaded %3.0f%% (%d MB)", 100 * copied / total, copied // 2**20)
            next_report += 0.1


def download(dataset: Dataset, raw_dir: Path) -> Path:
    """Download the archive into ``raw_dir`` unless a verified copy is already there."""
    target = raw_dir / dataset.archive
    if target.exists():
        try:
            verify_archive(target, dataset)
        except DatasetError as error:
            log.warning("existing archive is invalid (%s); downloading again", error)
            target.unlink()
        else:
            log.info("%s already downloaded and verified", target)
            return target

    if urlparse(dataset.url).scheme not in {"http", "https"}:
        raise DatasetError(f"refusing to download from non-HTTP URL: {dataset.url}")

    raw_dir.mkdir(parents=True, exist_ok=True)
    # Write to a .part file and rename only after verification, so an
    # interrupted or corrupt download never looks like a finished one.
    partial = target.with_name(target.name + ".part")
    log.info("downloading %s (%d MB) from %s", dataset.archive, dataset.size // 2**20, dataset.url)
    request = Request(dataset.url, headers={"User-Agent": USER_AGENT})  # noqa: S310 (scheme checked above)
    with (
        urlopen(request, timeout=TIMEOUT_SECONDS) as response,  # noqa: S310 (scheme checked above)
        partial.open("wb") as out,
    ):
        _copy_with_progress(response, out, dataset.size)
    try:
        verify_archive(partial, dataset)
    except DatasetError:
        partial.unlink()
        raise
    partial.replace(target)
    log.info("verified %s (md5 %s)", target, dataset.md5)
    return target


def extract(archive: Path, dest: Path) -> None:
    """Unpack a zip into ``dest``, refusing entries that would land outside it ("zip slip")."""
    root = dest.resolve()
    with zipfile.ZipFile(archive) as zf:
        for member in zf.infolist():
            if not (root / member.filename).resolve().is_relative_to(root):
                raise DatasetError(f"unsafe path in archive: {member.filename!r}")
        zf.extractall(root)


def fetch(dataset: Dataset, raw_dir: Path) -> Path:
    """Make sure the dataset is downloaded, verified and unpacked. Returns its folder.

    Safe to run again: it does nothing when the unpacked files are already present.
    """
    folder = raw_dir / dataset.folder
    if all((folder / name).is_file() for name in dataset.required_files):
        log.info("%s is ready in %s", dataset.name, folder)
        return folder

    archive = download(dataset, raw_dir)
    staging = folder.with_name(folder.name + ".tmp")
    shutil.rmtree(staging, ignore_errors=True)
    log.info("unpacking %s", archive.name)
    extract(archive, staging)
    missing = [name for name in dataset.required_files if not (staging / name).is_file()]
    if missing:
        raise DatasetError(f"{archive.name} is missing expected files: {missing}")
    shutil.rmtree(folder, ignore_errors=True)
    staging.rename(folder)
    log.info("%s is ready in %s", dataset.name, folder)
    return folder
