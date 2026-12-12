"""Cut a tiny, real HDFS fixture (~200 lines) out of the full dataset, for tests and CI.

It picks the first few normal and anomalous blocks, in order of first appearance,
and keeps every log line that mentions one of them. The result is a valid
miniature HDFS_v1: same line format, complete sessions, real labels.

Usage, from ml/ (after `task ml:download`):

    uv run python scripts/make_hdfs_fixture.py

Source: Loghub HDFS_v1 (https://doi.org/10.5281/zenodo.8196385), CC BY 4.0.
"""

from __future__ import annotations

import argparse
import csv
import re
from pathlib import Path

BLOCK_ID = re.compile(r"blk_-?\d+")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--raw", type=Path, default=Path("data/raw/HDFS_v1"))
    parser.add_argument("--out", type=Path, default=Path("tests/fixtures/hdfs_tiny"))
    parser.add_argument("--normal", type=int, default=7)
    parser.add_argument("--anomalous", type=int, default=3)
    parser.add_argument(
        "--max-length", type=int, default=30, help="skip blocks with longer sessions"
    )
    args = parser.parse_args()

    with (args.raw / "preprocessed" / "anomaly_label.csv").open(newline="") as f:
        labels = {row["BlockId"]: row["Label"] for row in csv.DictReader(f)}

    log_path = args.raw / "HDFS.log"
    # Pass 1: session length per block, the order blocks first appear in, and the
    # blocks that share a line with another block (those would drag unlabelled
    # partial sessions into the fixture, so they are not picked).
    lengths: dict[str, int] = {}
    shared: set[str] = set()
    with log_path.open(encoding="utf-8") as f:
        for line in f:
            blocks = list(dict.fromkeys(BLOCK_ID.findall(line)))
            if len(blocks) > 1:
                shared.update(blocks)
            for block in blocks:
                lengths[block] = lengths.get(block, 0) + 1

    wanted = {"Normal": args.normal, "Anomaly": args.anomalous}
    chosen: list[str] = []
    for block, length in lengths.items():  # dicts keep insertion (= first appearance) order
        label = labels[block]
        if block not in shared and length <= args.max_length and wanted[label] > 0:
            chosen.append(block)
            wanted[label] -= 1
        if not any(wanted.values()):
            break
    chosen_set = set(chosen)

    # Pass 2: every line that mentions a chosen block, in log order.
    args.out.mkdir(parents=True, exist_ok=True)
    kept = 0
    # newline="\n": write LF on every OS (text mode on Windows would write CRLF).
    with (
        log_path.open(encoding="utf-8") as src,
        (args.out / "HDFS.log").open("w", encoding="utf-8", newline="\n") as dst,
    ):
        for line in src:
            if chosen_set.intersection(BLOCK_ID.findall(line)):
                dst.write(line)
                kept += 1

    with (args.out / "anomaly_label.csv").open("w", newline="") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(["BlockId", "Label"])
        writer.writerows([block, labels[block]] for block in chosen)

    print(f"wrote {kept} lines for {len(chosen)} blocks to {args.out}")


if __name__ == "__main__":
    main()
