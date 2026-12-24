"""Cut the quality gate's sample (ADR 0083) out of the full datasets.

HDFS: about 2,000 complete sessions of the real log. Each split keeps its share, so the
chronological split of the sample falls where the full one does. Anomalies are kept 5 times
as often as they occur, or the test split would have 6 of them. Then sessions are added until
every template of the full log is in at least 3 (or in all it has): 34 of the 53 are in fewer
than 200 of the 575,061 sessions, most of them only in failures.

Shop: the minutes its window models learn from, and the labelled chaos checks.

Usage, from ml/ (after `task ml:repro` and `task ml:export-shop`):

    uv run python scripts/make_quality_sample.py

Source of the HDFS lines: Loghub HDFS_v1 (https://doi.org/10.5281/zenodo.8196385), CC BY 4.0.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import lzma
import re
import shutil
from pathlib import Path

import polars as pl

BLOCK_ID = re.compile(r"blk_-?\d+")
SHARES = {"train": 0.6, "val": 0.2, "test": 0.2}


def ordered(ids: pl.Series) -> list[str]:
    """In an order that is random and always the same: by each ID's hash."""
    return sorted(ids.to_list(), key=lambda i: hashlib.sha256(i.encode()).digest())


def choose(sessions: pl.DataFrame, total: int, boost: int, per_template: int) -> set[str]:
    chosen: set[str] = set()
    for split, share in SHARES.items():
        part = sessions.filter(pl.col("split") == split)
        size = round(total * share)
        anomalies = round(size * part["is_anomaly"].sum() / part.height * boost)
        for anomalous, count in ((True, anomalies), (False, size - anomalies)):
            pool = part.filter(pl.col("is_anomaly") == anomalous)["session_id"]
            chosen.update(ordered(pool)[:count])
    templates = (
        sessions.select("session_id", pl.col("template_ids").list.unique())
        .explode("template_ids")
        .group_by("template_ids")
        .agg("session_id")
        .sort("template_ids")
    )
    for ids in templates["session_id"]:
        missing = per_template - len(chosen.intersection(ids))
        if missing > 0:
            chosen.update([i for i in ordered(ids) if i not in chosen][:missing])
    return chosen


def write_hdfs(raw: Path, sessions_path: Path, out: Path, args: argparse.Namespace) -> None:
    columns = ["session_id", "is_anomaly", "split", "template_ids"]
    sessions = pl.read_parquet(sessions_path, columns=columns)
    chosen = choose(sessions, args.sessions, args.boost, args.per_template)

    lines: list[tuple[str, frozenset[str]]] = []
    with (raw / "HDFS.log").open(encoding="utf-8", newline="") as log:
        for line in log:
            blocks = frozenset(BLOCK_ID.findall(line))
            if not blocks.isdisjoint(chosen):
                lines.append((line.rstrip("\r\n"), blocks))
    # A block that shares a line with one that was not chosen would bring a part of it along.
    whole = chosen - {b for _, blocks in lines if not blocks <= chosen for b in blocks}
    kept = [line for line, blocks in lines if blocks <= whole]

    out.mkdir(parents=True, exist_ok=True)
    text = "".join(f"{line}\n" for line in kept).encode()
    (out / "HDFS.log.xz").write_bytes(lzma.compress(text, preset=9 | lzma.PRESET_EXTREME))
    labels = sessions.filter(pl.col("session_id").is_in(list(whole))).sort("session_id")
    with (out / "anomaly_label.csv").open("w", encoding="utf-8", newline="") as file:
        writer = csv.writer(file, lineterminator="\n")
        writer.writerow(["BlockId", "Label"])
        for block, anomalous in labels.select("session_id", "is_anomaly").iter_rows():
            writer.writerow([block, "Anomaly" if anomalous else "Normal"])
    print(
        f"HDFS: {len(whole):,} sessions ({labels['is_anomaly'].sum()} anomalous),"
        f" {len(kept):,} lines, {(out / 'HDFS.log.xz').stat().st_size:,} B;"
        f" left out {len(chosen) - len(whole)} that share a line with another block"
    )


def write_shop(processed: Path, out: Path) -> None:
    for name in ("baseline", "chaos-checks"):
        folder = out / name
        folder.mkdir(parents=True, exist_ok=True)
        windows = pl.read_parquet(processed / name / "windows.parquet")
        windows.write_parquet(folder / "windows.parquet", compression="zstd", compression_level=22)
        shutil.copyfile(processed / name / "summary.json", folder / "summary.json")
        size = (folder / "windows.parquet").stat().st_size
        print(f"shop, {name}: {windows.height:,} minutes, {size:,} B")


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--raw", type=Path, default=Path("data/raw/HDFS_v1"))
    parser.add_argument("--processed", type=Path, default=Path("data/processed"))
    parser.add_argument("--out", type=Path, default=Path("tests/fixtures/quality"))
    parser.add_argument("--sessions", type=int, default=2000)
    parser.add_argument("--boost", type=int, default=5, help="anomalies are kept this much more")
    parser.add_argument("--per-template", type=int, default=3)
    args = parser.parse_args()
    write_hdfs(args.raw, args.processed / "hdfs_v1" / "sessions.parquet", args.out / "hdfs", args)
    write_shop(args.processed / "shop", args.out / "shop")


if __name__ == "__main__":
    main()
