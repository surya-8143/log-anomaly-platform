"""The ``logad`` command line. Paths are relative to the ``ml/`` folder, where DVC runs."""

from __future__ import annotations

import argparse
import logging
from collections.abc import Sequence
from pathlib import Path

from logad.datasets import DATASETS, fetch


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="logad", description="Log anomaly detection toolkit.")
    commands = parser.add_subparsers(dest="command", required=True)

    download = commands.add_parser("download", help="download, verify and unpack a dataset")
    download.add_argument("dataset", choices=sorted(DATASETS))
    download.add_argument("--raw-dir", type=Path, default=Path("data/raw"))

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    if args.command == "download":
        folder = fetch(DATASETS[args.dataset], args.raw_dir)
        print(folder)
    return 0
