"""The ``logad`` command line. Paths are relative to the ``ml/`` folder, where DVC runs."""

from __future__ import annotations

import argparse
import io
import json
import logging
import os
import sys
from collections.abc import Sequence
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from logad.datasets import DATASETS, fetch


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="logad", description="Log anomaly detection toolkit.")
    commands = parser.add_subparsers(dest="command", required=True)

    download = commands.add_parser("download", help="download, verify and unpack a dataset")
    download.add_argument("dataset", choices=sorted(DATASETS))
    download.add_argument("--raw-dir", type=Path, default=Path("data/raw"))

    parse = commands.add_parser("parse", help="parse a raw HDFS log into templates (Parquet)")
    parse.add_argument("--log", type=Path, default=Path("data/raw/HDFS_v1/HDFS.log"))
    parse.add_argument("--out-dir", type=Path, default=Path("data/interim/hdfs_v1"))
    parse.add_argument("--max-lines", type=int, default=None, help="parse only the first N lines")
    parse.add_argument("--sim-th", type=float, help="Drain similarity threshold (default: tuned)")
    parse.add_argument("--depth", type=int, help="Drain parse-tree depth (default: tuned)")

    sessionize = commands.add_parser("sessionize", help="group lines into labelled block sessions")
    sessionize.add_argument(
        "--events", type=Path, default=Path("data/interim/hdfs_v1/events.parquet")
    )
    sessionize.add_argument(
        "--labels", type=Path, default=Path("data/raw/HDFS_v1/preprocessed/anomaly_label.csv")
    )
    sessionize.add_argument("--out-dir", type=Path, default=Path("data/processed/hdfs_v1"))
    sessionize.add_argument(
        "--train", type=float, default=0.6, help="fraction of sessions for training"
    )
    sessionize.add_argument("--val", type=float, default=0.2, help="fraction for validation")

    featurize = commands.add_parser("featurize", help="event-count matrix per session (Parquet)")
    featurize.add_argument(
        "--sessions", type=Path, default=Path("data/processed/hdfs_v1/sessions.parquet")
    )
    featurize.add_argument("--out-dir", type=Path, default=Path("data/processed/hdfs_v1"))
    featurize.add_argument(
        "--no-oov", action="store_true", help="drop templates unseen in training"
    )

    train = commands.add_parser("train", help="fit the baseline models and score val/test")
    train.add_argument(
        "--features", type=Path, default=Path("data/processed/hdfs_v1/features.parquet")
    )
    train.add_argument("--model-dir", type=Path, default=Path("data/models/hdfs_v1"))
    train.add_argument("--scores", type=Path, default=Path("data/processed/hdfs_v1/scores.parquet"))
    train.add_argument(
        "--params", type=Path, help="settings file; its `models` section configures the models"
    )

    train_deep = commands.add_parser(
        "train-deep", help="train DeepLog (needs PyTorch: ml[train]) and score val/test"
    )
    train_deep.add_argument(
        "--sessions", type=Path, default=Path("data/processed/hdfs_v1/sessions.parquet")
    )
    train_deep.add_argument("--model-dir", type=Path, default=Path("data/models/hdfs_v1_deeplog"))
    train_deep.add_argument(
        "--scores", type=Path, default=Path("data/processed/hdfs_v1/scores_deeplog.parquet")
    )
    train_deep.add_argument(
        "--params", type=Path, help="settings file; its `deeplog` section configures the model"
    )

    bundle = commands.add_parser(
        "kaggle-bundle",
        help="write the sessions file to upload to Kaggle for GPU training (no test labels)",
    )
    bundle.add_argument(
        "--sessions", type=Path, default=Path("data/processed/hdfs_v1/sessions.parquet")
    )
    bundle.add_argument("--out", type=Path, default=Path("data/kaggle/hdfs_v1_sessions.parquet"))

    commands.add_parser(
        "kaggle-train",
        help="train LogBERT here, export, check and zip it (what the Kaggle notebook runs)",
    )

    imported = commands.add_parser(
        "import-external",
        help="check the Kaggle notebook's zip against the local data and log it to MLflow",
    )
    imported.add_argument("--zip", type=Path, default=Path("data/kaggle/logbert_output.zip"))
    imported.add_argument(
        "--sessions", type=Path, default=Path("data/processed/hdfs_v1/sessions.parquet")
    )
    imported.add_argument("--model-dir", type=Path, default=Path("data/models/hdfs_v1_logbert"))
    imported.add_argument(
        "--scores", type=Path, default=Path("data/processed/hdfs_v1/scores_logbert.parquet")
    )
    imported.add_argument("--no-track", action="store_true", help="import without MLflow")

    evaluate = commands.add_parser(
        "evaluate", help="choose thresholds on val, measure test once, write the benchmark"
    )
    # Repeatable: one --scores, --summary and --model-dir per training stage.
    evaluate.add_argument(
        "--scores", type=Path, action="append", help="scores file (default: every stage's)"
    )
    evaluate.add_argument(
        "--summary", type=Path, action="append", help="train summary (default: every stage's)"
    )
    evaluate.add_argument("--out-dir", type=Path, default=Path("reports/hdfs_v1"))
    evaluate.add_argument(
        "--benchmark", type=Path, default=Path("../docs/results/hdfs-benchmark.md")
    )
    evaluate.add_argument(
        "--figure", type=Path, default=Path("../docs/results/img/hdfs-pr-curves.png")
    )
    evaluate.add_argument(
        "--model-dir",
        type=Path,
        action="append",
        help="model files to log (default: every stage's)",
    )
    evaluate.add_argument(
        "--latency",
        type=Path,
        default=Path("reports/hdfs_v1/latency.json"),
        help="timings and sizes from `logad bench`, for the cost table (skipped if missing)",
    )
    evaluate.add_argument("--params", type=Path, help="settings file, logged with the run")
    evaluate.add_argument(
        "--no-track", action="store_true", help="do not log to MLflow even if it is configured"
    )

    export = commands.add_parser(
        "export-onnx", help="export PCA and DeepLog to ONNX and check them against the originals"
    )
    export.add_argument("--pca", type=Path, default=Path("data/models/hdfs_v1/pca.joblib"))
    export.add_argument("--deeplog-dir", type=Path, default=Path("data/models/hdfs_v1_deeplog"))
    export.add_argument(
        "--features", type=Path, default=Path("data/processed/hdfs_v1/features.parquet")
    )
    export.add_argument(
        "--sessions", type=Path, default=Path("data/processed/hdfs_v1/sessions.parquet")
    )
    export.add_argument("--out-dir", type=Path, default=Path("data/models/hdfs_v1_onnx"))
    export.add_argument("--report", type=Path, default=Path("reports/hdfs_v1/onnx_parity.json"))

    bench = commands.add_parser(
        "bench", help="time every model's inference, original and ONNX (run export-onnx first)"
    )
    bench.add_argument("--pca", type=Path, default=Path("data/models/hdfs_v1/pca.joblib"))
    bench.add_argument("--deeplog-dir", type=Path, default=Path("data/models/hdfs_v1_deeplog"))
    bench.add_argument("--onnx-dir", type=Path, default=Path("data/models/hdfs_v1_onnx"))
    bench.add_argument(
        "--sessions", type=Path, default=Path("data/processed/hdfs_v1/sessions.parquet")
    )
    bench.add_argument(
        "--logbert-dir",
        type=Path,
        default=Path("data/models/hdfs_v1_logbert"),
        help="the imported LogBERT model; timed if it is there",
    )
    bench.add_argument("--out", type=Path, default=Path("reports/hdfs_v1/latency.json"))

    register = commands.add_parser(
        "register", help="register the ONNX models in MLflow; set champion and challenger"
    )
    register.add_argument(
        "--evaluation", type=Path, default=Path("reports/hdfs_v1/evaluation.json")
    )
    register.add_argument(
        "--onnx-dir",
        type=Path,
        action="append",
        help="folders with ONNX files, searched in order (default: the export's, then"
        " the LogBERT import's)",
    )
    register.add_argument("--parity", type=Path, default=Path("reports/hdfs_v1/onnx_parity.json"))
    register.add_argument("--model-card", type=Path, default=Path("../docs/model-card.md"))

    fetch = commands.add_parser(
        "fetch-model", help="download a registered model by alias and show what it is"
    )
    fetch.add_argument("--alias", default="champion")
    fetch.add_argument("--dest", type=Path, default=Path("data/models/registry"))

    check = commands.add_parser(
        "check-parse", help="compare templates with Loghub's reference events"
    )
    check.add_argument(
        "--sessions", type=Path, default=Path("data/processed/hdfs_v1/sessions.parquet")
    )
    check.add_argument(
        "--templates", type=Path, default=Path("data/interim/hdfs_v1/templates.parquet")
    )
    check.add_argument("--reference", type=Path, default=Path("data/raw/HDFS_v1/preprocessed"))
    check.add_argument("--out", type=Path, default=Path("data/processed/hdfs_v1/parse_check.json"))

    shop = commands.add_parser(
        "export",
        help="the shop's logs from platform-db as traces and windows (Parquet), with fault labels",
    )
    period = shop.add_mutually_exclusive_group()
    period.add_argument("--campaign", type=int, help="the period of this chaos campaign")
    period.add_argument(
        "--since",
        type=_moment,
        help="ISO time, UTC unless it says otherwise (default: oldest line)",
    )
    shop.add_argument("--until", type=_moment, help="ISO time, excluded (default: newest line)")
    shop.add_argument("--window", type=int, default=60, help="window length in seconds")
    shop.add_argument(
        "--margin",
        type=int,
        default=120,
        help="seconds after a fault ends that still count as the fault (recovery)",
    )
    shop.add_argument(
        "--out-dir",
        type=Path,
        help="default data/processed/shop/baseline, or .../campaign-<id> with --campaign",
    )
    shop.add_argument(
        "--database-url",
        default=os.environ.get("PLATFORM_DATABASE_URL"),
        help="platform-db (default: PLATFORM_DATABASE_URL, else the local stack's)",
    )

    training = commands.add_parser(
        "training-data",
        help="the minutes the detector kept, for a retraining, and which are normal (Parquet)",
    )
    training.add_argument("--since", type=_moment, help="ISO time, UTC unless it says otherwise")
    training.add_argument("--until", type=_moment, help="ISO time, excluded")
    training.add_argument(
        "--margin",
        type=int,
        default=120,
        help="seconds after a fault ends that still count as the fault (recovery)",
    )
    training.add_argument(
        "--incidents-are-normal",
        action="store_true",
        help="the shop was changed on purpose, and the incidents since --since are the change",
    )
    training.add_argument("--out-dir", type=Path, default=Path("data/processed/shop/training"))
    training.add_argument(
        "--database-url",
        default=os.environ.get("PLATFORM_DATABASE_URL"),
        help="platform-db (default: PLATFORM_DATABASE_URL, else the local stack's)",
    )

    retrain = commands.add_parser(
        "retrain",
        help="train the shop's models again on the minutes the detector kept, and register each"
        " as challenger if it beats the champion (ADR 0105)",
    )
    retrain.add_argument(
        "--since", type=_moment, help="learn only from here on: ISO time, UTC unless it says so"
    )
    retrain.add_argument(
        "--incidents-are-normal",
        action="store_true",
        help="the shop was changed on purpose, and the incidents since --since are the change",
    )
    retrain.add_argument(
        "--dry-run", action="store_true", help="train and compare, but register nothing"
    )
    retrain.add_argument("--work-dir", type=Path, default=Path("data/retraining"))
    retrain.add_argument(
        "--params", type=Path, help="settings file (retraining, shop_windows, shop_traces)"
    )
    retrain.add_argument(
        "--database-url",
        default=os.environ.get("PLATFORM_DATABASE_URL"),
        help="platform-db (default: PLATFORM_DATABASE_URL, else the local stack's)",
    )

    promote = commands.add_parser(
        "promote",
        help="decide about each challenger that judged beside the champion for a day: it becomes"
        " the champion, or is dropped (ADR 0106)",
    )
    promote.add_argument("--dry-run", action="store_true", help="only say what would be done")
    retrain.add_argument(
        "--by", choices=("hand", "schedule", "admin"), default="hand",
        help="who wants it, for the history in the dashboard (ADR 0108); admin: only if an"
        " admin asked for it there",
    )  # fmt: skip
    for command in (retrain, promote):
        command.add_argument(
            "--wait", type=float, default=0.0, metavar="SECONDS",
            help="how long platform-db and MLflow may take to answer: for a run that nobody"
            " watches (ADR 0107)",
        )  # fmt: skip
    promote.add_argument("--params", type=Path, help="settings file (retraining)")
    promote.add_argument(
        "--database-url",
        default=os.environ.get("PLATFORM_DATABASE_URL"),
        help="platform-db (default: PLATFORM_DATABASE_URL, else the local stack's)",
    )

    chaos_eval = commands.add_parser(
        "chaos-eval",
        help="how well a chaos campaign's faults were caught: recall, precision, false alarms,"
        " time-to-detect (ADR 0043)",
    )
    chaos_eval.add_argument(
        "--campaign", type=int, help="its ID (default: the latest campaign that has ended)"
    )
    chaos_eval.add_argument(
        "--margin",
        type=int,
        default=120,
        help="seconds after a fault was healed that its symptoms still count as the fault",
    )
    chaos_eval.add_argument(
        "--results", type=Path, default=Path("../docs/results/chaos-eval.md"), help="the page"
    )
    chaos_eval.add_argument(
        "--report-dir",
        type=Path,
        default=Path("reports/chaos"),
        help="where campaign-<id>.json goes: every fault and incident, and the numbers",
    )
    chaos_eval.add_argument(
        "--database-url",
        default=os.environ.get("PLATFORM_DATABASE_URL"),
        help="platform-db (default: PLATFORM_DATABASE_URL, else the local stack's)",
    )

    record = commands.add_parser(
        "record-behaviour",
        help="record real minutes of a campaign, with the live detector's verdicts, for the"
        " detector's model-behaviour tests (ADR 0044)",
    )
    record.add_argument(
        "--campaign", type=int, help="its ID (default: the latest campaign that has ended)"
    )
    record.add_argument(
        "--margin",
        type=int,
        default=120,
        help="seconds after a fault was healed that its minutes are not normal (ADR 0043)",
    )
    record.add_argument(
        "--out",
        type=Path,
        default=Path("../services/detector/tests/fixtures/recorded"),
        help="where the campaign-<id>/ folder of cases goes",
    )
    record.add_argument(
        "--database-url",
        default=os.environ.get("PLATFORM_DATABASE_URL"),
        help="platform-db (default: PLATFORM_DATABASE_URL, else the local stack's)",
    )

    windows = commands.add_parser(
        "train-shop-windows",
        help="the shop's window model: PCA (deployed, ONNX) and Isolation Forest per service",
    )
    windows.add_argument("--baseline", type=Path, default=Path("data/processed/shop/baseline"))
    windows.add_argument(
        "--dev",
        type=Path,
        default=Path("data/processed/shop/chaos-checks"),
        help="a labelled export of real faults, to see how each model does (skipped if absent)",
    )
    windows.add_argument("--out-dir", type=Path, default=Path("data/models/shop_windows"))
    windows.add_argument("--metrics", type=Path, default=Path("reports/shop/windows.json"))
    windows.add_argument("--results", type=Path, default=Path("../docs/results/shop-windows.md"))
    windows.add_argument("--params", type=Path, help="settings file (shop_windows)")

    register_windows = commands.add_parser(
        "register-shop-windows", help="register the shop's window model in MLflow as champion"
    )
    register_windows.add_argument(
        "--model-dir", type=Path, default=Path("data/models/shop_windows")
    )

    traces = commands.add_parser(
        "train-shop-traces",
        help="the shop's trace model: known patterns (deployed) and LogBERT-lite (needs ml[train])",
    )
    traces.add_argument("--baseline", type=Path, default=Path("data/processed/shop/baseline"))
    traces.add_argument(
        "--dev",
        type=Path,
        default=Path("data/processed/shop/chaos-checks"),
        help="a labelled export of real faults, to see how each model does (skipped if absent)",
    )
    traces.add_argument("--out-dir", type=Path, default=Path("data/models/shop_traces"))
    traces.add_argument("--metrics", type=Path, default=Path("reports/shop/traces.json"))
    traces.add_argument("--results", type=Path, default=Path("../docs/results/shop-traces.md"))
    traces.add_argument("--params", type=Path, help="settings file (shop_traces)")

    register_traces = commands.add_parser(
        "register-shop-traces", help="register the shop's trace model in MLflow as champion"
    )
    register_traces.add_argument("--model-dir", type=Path, default=Path("data/models/shop_traces"))

    gate = commands.add_parser(
        "gate", help="train on the small sample; fails if a model got worse (needs ml[train])"
    )
    gate.add_argument("--sample", type=Path, default=Path("tests/fixtures/quality"))
    gate.add_argument("--recorded", type=Path, default=Path("reports/quality/metrics.json"))
    gate.add_argument("--work-dir", type=Path, default=Path("data/interim/gate"))
    gate.add_argument("--record", action="store_true", help="record the results instead")

    benchmark = commands.add_parser(
        "benchmark",
        help="train on the full HDFS_v1; fails if a model is worse than published",
    )
    benchmark.add_argument("--raw", type=Path, default=Path("data/raw/HDFS_v1"))
    benchmark.add_argument("--published", type=Path, default=Path("reports/hdfs_v1/metrics.json"))
    benchmark.add_argument("--work-dir", type=Path, default=Path("data/interim/benchmark"))
    for quality in (gate, benchmark):
        quality.add_argument("--params", type=Path, default=Path("params.yaml"))
        quality.add_argument("--summary", type=Path, help="also append the table to this file")

    return parser


def _moment(value: str) -> datetime:
    """An ISO 8601 time; one without a zone is UTC."""
    moment = datetime.fromisoformat(value)
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


#: Where ONNX files are: the export stage's, then the LogBERT import's (ADR 0013).
ONNX_DIRS = (Path("data/models/hdfs_v1_onnx"), Path("data/models/hdfs_v1_logbert"))

#: What each training stage writes, in benchmark order (dvc.yaml: train, train_deep, and
#: import_logbert for the model trained on Kaggle). evaluate's DVC deps list the same files.
STAGE_OUTPUTS = {
    "scores": [
        Path("data/processed/hdfs_v1/scores.parquet"),
        Path("data/processed/hdfs_v1/scores_deeplog.parquet"),
        Path("data/processed/hdfs_v1/scores_logbert.parquet"),
    ],
    "summary": [
        Path("data/models/hdfs_v1/train_summary.json"),
        Path("data/models/hdfs_v1_deeplog/train_summary.json"),
        Path("data/models/hdfs_v1_logbert/train_summary.json"),
    ],
    "model_dir": [
        Path("data/models/hdfs_v1"),
        Path("data/models/hdfs_v1_deeplog"),
        Path("data/models/hdfs_v1_logbert"),
    ],
}


def _default_stage_outputs(args: argparse.Namespace) -> None:
    """Fill the repeatable evaluate options that were not given with every stage's files.

    argparse's ``append`` adds to a list default instead of replacing it, hence this.
    """
    for name, paths in STAGE_OUTPUTS.items():
        if getattr(args, name) is None:
            setattr(args, name, list(paths))


def _track(args: argparse.Namespace, reports: list[Any]) -> None:
    """Log the evaluation to MLflow when a server is configured and answering.

    A missing server is a warning, not an error: the pipeline's files are still valid.
    """
    from logad.params import load_params
    from logad.tracking import log_evaluation, server_is_up, tracking_uri

    log = logging.getLogger("logad")
    uri = tracking_uri()
    if args.no_track or uri is None:
        log.info("MLflow tracking is off (no MLFLOW_TRACKING_URI, or --no-track)")
        return
    if not server_is_up(uri):
        log.warning("MLflow at %s is not answering; start it with `task up PROFILES=ml`", uri)
        return
    figure: Path = args.figure
    trained = [m for path in args.summary for m in json.loads(path.read_text(encoding="utf-8"))]
    run_id = log_evaluation(
        reports,
        trained,
        uri=uri,
        experiment="hdfs_v1",
        params=load_params(args.params),
        files=[
            args.benchmark,
            figure,
            figure.with_name(f"{figure.stem}-dark{figure.suffix}"),
            args.out_dir / "metrics.json",
            args.out_dir / "evaluation.json",
        ],
        model_dirs=args.model_dir,
    )
    print(f"logged to MLflow: {uri} (run {run_id})")


def _import_external(args: argparse.Namespace) -> int:
    """Check and import the notebook's zip, then log it to MLflow (ADR 0013)."""
    from logad.external import ImportCheckError, import_logbert, log_import
    from logad.tracking import server_is_up, tracking_uri

    if not args.zip.is_file():
        print(f"no {args.zip}: run the Kaggle notebook (docs/runbooks/kaggle-logbert.md) first")
        return 1
    try:
        report = import_logbert(args.zip, args.sessions, args.model_dir, args.scores)
    except ImportCheckError as error:
        print(f"import refused: {error}")
        return 1
    gpu = report.environment.get("gpu", "none")
    where = report.environment.get("device", "?") + (f", {gpu}" if gpu != "none" else "")
    print(
        f"imported {report.model} (trained on {where}):"
        f" {report.sessions:,} sessions, {report.distinct_sequences:,} distinct re-scored here,"
        f" {report.scores_differing} differ; val AP {report.val_average_precision:.4f}"
        f" at g = {report.top_g}"
    )
    print(f"wrote {args.model_dir} and {args.scores}")
    uri = tracking_uri()
    if args.no_track:
        return 0
    if uri is None or not server_is_up(uri):
        print(
            "not logged: MLflow is not reachable. Start it with `task up PROFILES=ml` and run"
            " this again (the same zip is logged once)."
        )
        return 1
    run_id, existed = log_import(report, args.model_dir, uri=uri)
    print(f"{'already logged' if existed else 'logged'} to MLflow: {uri} (run {run_id})")
    return 0


def _export_shop(args: argparse.Namespace) -> int:
    """Write the shop's dataset from platform-db (task 5.2, ADR 0032)."""
    from logad.shop import DEFAULT_DATABASE_URL, ExportError, UnreachableError, export_shop

    if args.campaign is not None and args.until is not None:
        print("--until goes with --since, not with --campaign (a campaign has its own end)")
        return 1
    name = "baseline" if args.campaign is None else f"campaign-{args.campaign}"
    out_dir = args.out_dir or Path("data/processed/shop") / name
    try:
        summary = export_shop(
            args.database_url or DEFAULT_DATABASE_URL,
            out_dir,
            window_s=args.window,
            margin_s=args.margin,
            since=args.since,
            until=args.until,
            campaign=args.campaign,
        )
    except ModuleNotFoundError as error:
        if error.name != "psycopg":
            raise
        print("logad export needs psycopg: uv sync --all-packages --all-extras")
        return 1
    except (ExportError, UnreachableError) as error:
        print(f"nothing exported: {error}")
        return 1
    print(json.dumps(summary, indent=2))
    print(f"wrote {out_dir}")
    return 0


def _training_data(args: argparse.Namespace) -> int:
    """Write what a retraining learns from (task 12.2, ADR 0104)."""
    from logad.shop import DEFAULT_DATABASE_URL, ExportError, UnreachableError
    from logad.training_data import export_training

    if args.incidents_are_normal and args.since is None:
        print("--incidents-are-normal needs --since: the time the shop was changed")
        return 1
    try:
        summary = export_training(
            args.database_url or DEFAULT_DATABASE_URL,
            args.out_dir,
            margin_s=args.margin,
            since=args.since,
            until=args.until,
            incidents_are_normal=args.incidents_are_normal,
        )
    except ModuleNotFoundError as error:
        if error.name != "psycopg":
            raise
        print("logad training-data needs psycopg: uv sync --all-packages --all-extras")
        return 1
    except (ExportError, UnreachableError) as error:
        print(f"nothing exported: {error}")
        return 1
    print(json.dumps(summary, indent=2))
    print(f"wrote {args.out_dir}")
    return 0


def _retrain(args: argparse.Namespace) -> int:
    """Train challengers and let them try to beat the champions (task 12.3, ADR 0105)."""
    from logad.params import load_params
    from logad.retrain import NoChampionError, RetrainSettings, basis, retrain
    from logad.runs import NobodyAskedError, asked
    from logad.shop import DEFAULT_DATABASE_URL, ExportError, UnreachableError
    from logad.shop_traces import TraceSettings
    from logad.shop_windows import WindowSettings
    from logad.tracking import tracking_uri
    from logad.training_data import NotEnoughDataError
    from logad.unattended import BusyError, wait_for_database, wait_until_up

    if args.incidents_are_normal and args.since is None:
        print("--incidents-are-normal needs --since: the time the shop was changed")
        return 1
    database_url = args.database_url or DEFAULT_DATABASE_URL
    uri = tracking_uri()
    if uri is None:
        print(NO_MLFLOW)
        return 1
    params = load_params(args.params)
    try:
        if args.by == "admin":  # a look every few minutes, mostly for nothing
            wait_for_database(database_url, args.wait)
            if not asked(database_url):
                raise NobodyAskedError("nobody asked for a retraining")
        if args.wait > 0:
            wait_until_up(uri, database_url, args.wait)
        report = retrain(
            database_url,
            args.work_dir,
            uri=uri,
            settings=RetrainSettings.from_mapping(params.get("retraining")),
            window_settings=WindowSettings.from_mapping(params.get("shop_windows")),
            trace_settings=TraceSettings.from_mapping(params.get("shop_traces")),
            since=args.since,
            incidents_are_normal=args.incidents_are_normal,
            by=args.by,
            dry_run=args.dry_run,
        )
    except ModuleNotFoundError as error:
        if error.name not in ("psycopg", "onnx"):
            raise
        print(f"logad retrain needs {error.name}: uv sync --all-packages --all-extras")
        return 1
    except (NobodyAskedError, NotEnoughDataError) as error:  # an answer, not a failure
        print(f"not trained: {error}")
        return 0
    except (BusyError, ExportError, NoChampionError, UnreachableError) as error:
        print(f"not trained: {error}")
        return 1
    print(basis(report))
    for name, model in report["models"].items():
        said = "passed" if model["passed"] else "turned down"
        version = "" if model["version"] is None else f" version {model['version']}"
        print(f"{name}{version} {said}: {model['why']}")
    return 0


NO_MLFLOW = "MLflow is not reachable: start it with `task up PROFILES=ml` (MLFLOW_TRACKING_URI)"


def _mlflow(database_url: str, wait_s: float) -> str | None:
    """Where MLflow is, once it answers, and platform-db too if there is time to wait. None,
    and a word about it, if MLflow does not."""
    from logad.tracking import server_is_up, tracking_uri
    from logad.unattended import wait_until_up

    uri = tracking_uri()
    if uri is not None and wait_s > 0:
        wait_until_up(uri, database_url, wait_s)
    if uri is None or not server_is_up(uri):
        print(NO_MLFLOW)
        return None
    return uri


def _promote(args: argparse.Namespace) -> int:
    """Decide about the challengers after their time beside the champions (ADR 0106)."""
    from logad.params import load_params
    from logad.promotion import promote
    from logad.retrain import RetrainSettings
    from logad.shop import DEFAULT_DATABASE_URL, ExportError, UnreachableError
    from logad.unattended import BusyError

    database_url = args.database_url or DEFAULT_DATABASE_URL
    uri = _mlflow(database_url, args.wait)
    if uri is None:
        return 1
    try:
        answers = promote(
            database_url,
            uri=uri,
            settings=RetrainSettings.from_mapping(load_params(args.params).get("retraining")),
            dry_run=args.dry_run,
        )
    except ModuleNotFoundError as error:
        if error.name != "psycopg":
            raise
        print("logad promote needs psycopg: uv sync --all-packages --all-extras")
        return 1
    except (BusyError, ExportError, UnreachableError) as error:
        print(f"nothing decided: {error}")
        return 1
    would = "would be " if args.dry_run else ""
    for answer in answers:
        version = "" if answer.version is None else f" version {answer.version}"
        state = f"{would if answer.state in ('promoted', 'dropped') else ''}{answer.state}"
        said = f"{state}: {answer.why}" if answer.state != "none" else answer.why
        print(f"{answer.model}{version}: {said}")
    return 0


def _chaos_eval(args: argparse.Namespace) -> int:
    """Evaluate a chaos campaign against the incidents it caused (task 5.6, ADR 0043)."""
    from logad.chaos_eval import EvaluationError, evaluate_campaign
    from logad.shop import DEFAULT_DATABASE_URL, UnreachableError

    if args.margin < 0:
        print("--margin is a number of seconds, 0 or more")
        return 1
    try:
        report = evaluate_campaign(
            args.database_url or DEFAULT_DATABASE_URL,
            args.results,
            args.report_dir,
            campaign=args.campaign,
            margin_s=args.margin,
        )
    except ModuleNotFoundError as error:
        if error.name != "psycopg":
            raise
        print("logad chaos-eval needs psycopg: uv sync --all-packages --all-extras")
        return 1
    except (EvaluationError, UnreachableError) as error:
        print(f"nothing evaluated: {error}")
        return 1
    s, ttd = report["summary"], report["summary"]["time_to_detect_s"]

    def seconds(value: float | None) -> str:
        return "-" if value is None else f"{value:.0f} s"

    per_hour = s["false_alarms_per_hour"]
    print(
        f"campaign {report['campaign']['id']}: {s['detected']} of {s['faults']} faults detected,"
        f" {s['matched']} of {s['incidents']} incidents matched a fault,"
        f" {s['false_alarms']} false alarms in {s['normal_hours']:.1f} h of normal traffic"
        + ("" if per_hour is None else f" ({per_hour:.2f} an hour)")
    )
    print(
        f"time-to-detect: median {seconds(ttd['median'])}, p90 {seconds(ttd['p90'])},"
        f" slowest {seconds(ttd['max'])}"
    )
    for name, sc in report["scenarios"].items():
        print(
            f"  {name:<15} {sc['detected']} of {sc['faults']} detected,"
            f" median {seconds(sc['median_s'])}"
        )
    written = args.report_dir / f"campaign-{report['campaign']['id']}.json"
    print(f"wrote {args.results} and {written}")
    return 0


def _record_behaviour(args: argparse.Namespace) -> int:
    """Record a campaign's cases for the detector's model-behaviour tests (ADR 0044)."""
    from logad.behaviour import record_campaign
    from logad.chaos_eval import EvaluationError
    from logad.shop import DEFAULT_DATABASE_URL, UnreachableError

    if args.margin < 0:
        print("--margin is a number of seconds, 0 or more")
        return 1
    try:
        written = record_campaign(
            args.database_url or DEFAULT_DATABASE_URL,
            args.out,
            campaign=args.campaign,
            margin_s=args.margin,
        )
    except ModuleNotFoundError as error:
        if error.name != "psycopg":
            raise
        print("logad record-behaviour needs psycopg: uv sync --all-packages --all-extras")
        return 1
    except (EvaluationError, UnreachableError) as error:
        print(f"nothing recorded: {error}")
        return 1
    if not written:
        print("nothing recorded: the detector scored no minute of that campaign")
        return 1
    names = ", ".join(p.stem for p in written)
    print(f"wrote {len(written)} cases into {written[0].parent}: {names}")
    return 0


def _train_shop_windows(args: argparse.Namespace) -> int:
    """Train the shop's window model (task 5.3, ADR 0033)."""
    from logad.params import load_params
    from logad.shop_windows import WindowSettings, train_shop_windows

    if not (args.baseline / "windows.parquet").is_file():
        print(f"no {args.baseline}: export the baseline first (docs/runbooks/shop-baseline.md)")
        return 1
    dev = args.dev if (args.dev / "windows.parquet").is_file() else None
    if dev is None:
        print(f"no {args.dev}: training without the dev set of real faults")
    settings = WindowSettings.from_mapping(load_params(args.params).get("shop_windows"))
    report = train_shop_windows(
        args.baseline, args.out_dir, args.metrics, settings, dev_dir=dev, results_path=args.results
    )
    for service, s in report["services"].items():
        t = s["thresholds"]
        print(
            f"{service:<16} {s['windows']['train']:>5} training minutes, {s['keys']:>2} keys;"
            f" thresholds: PCA {t['pca']:.4f}, Isolation Forest {t['iforest']:.4f}"
        )
    if report["dev"] is not None:
        for name, m in report["dev"]["models"].items():
            print(
                f"dev set, {name:<8} caught {m['faults_caught']} of {m['faults']} faults,"
                f" {len(m['alarms_outside_faults'])} alarms outside faults"
            )
    print(f"wrote {args.out_dir} and {args.metrics}")
    return 0


def _train_shop_traces(args: argparse.Namespace) -> int:
    """Train the shop's trace model (task 5.3, ADR 0034)."""
    from logad.params import load_params
    from logad.shop_traces import TITLES, TraceSettings, train_shop_traces

    if not (args.baseline / "traces.parquet").is_file():
        print(f"no {args.baseline}: export the baseline first (docs/runbooks/shop-baseline.md)")
        return 1
    dev = args.dev if (args.dev / "traces.parquet").is_file() else None
    if dev is None:
        print(f"no {args.dev}: training without the dev set of real faults")
    settings = TraceSettings.from_mapping(load_params(args.params).get("shop_traces"))
    report = train_shop_traces(
        args.baseline, args.out_dir, args.metrics, settings, dev_dir=dev, results_path=args.results
    )
    t = report["traces"]
    print(
        f"{t['train']:,} training traces, {report['patterns']} known patterns;"
        f" LogBERT-lite trained in {report['logbert']['fit_seconds']:.0f} s"
    )
    for name, m in report["models"].items():
        line = (
            f"{TITLES[name]:<16} {m['held_out_alerts']} of {t['calibrate']:,} held-out traces alert"
        )
        if report["dev"] is not None:
            d = report["dev"]["models"][name]
            alarms = len(d["alarms_outside_faults"])
            line += (
                f"; dev set: caught {d['faults_caught']} of {d['faults']} faults,"
                f" {alarms} alarm{'' if alarms == 1 else 's'} outside faults"
            )
        print(line)
    print(f"wrote {args.out_dir} and {args.metrics}")
    return 0


def _quality(args: argparse.Namespace) -> int:
    """The quality gate, or the full benchmark (task 9.3, ADR 0083)."""
    from logad import quality
    from logad.params import load_params

    params = load_params(args.params)
    if args.command == "gate":
        passed, table = quality.gate(
            args.sample, args.recorded, args.work_dir, params, record=args.record
        )
    else:
        passed, table = quality.benchmark(args.raw, args.published, args.work_dir, params)
    print(table)
    if args.summary is not None:
        with args.summary.open("a", encoding="utf-8", newline="\n") as file:
            file.write(table)
    return 0 if passed else 1


def _register_shop(args: argparse.Namespace, register: Any, name: str) -> int:
    from logad.tracking import server_is_up, tracking_uri

    uri = tracking_uri()
    if uri is None or not server_is_up(uri):
        print("MLflow is not reachable: start it with `task up PROFILES=ml` (MLFLOW_TRACKING_URI)")
        return 1
    version = register(args.model_dir, uri=uri)
    print(f"{name} version {version} is now champion ({uri})")
    return 0


def _use_utf8_output() -> None:
    """Write stdout and stderr as UTF-8, and never crash on a character a stream can't take.

    When output goes to a pipe or file on Windows (as under DVC), Python uses the
    ANSI code page (cp1252), and MLflow prints an emoji after every run.
    """
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")


def main(argv: Sequence[str] | None = None) -> int:
    _use_utf8_output()
    args = _build_parser().parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    # Heavy imports (Polars, Drain3) only for the commands that need them.
    if args.command == "download":
        print(fetch(DATASETS[args.dataset], args.raw_dir))
    elif args.command == "parse":
        from log_templates import DrainSettings, TemplateParser
        from logad.hdfs import parse_log

        overrides = {"sim_th": args.sim_th, "depth": args.depth}
        settings = DrainSettings(**{k: v for k, v in overrides.items() if v is not None})
        parser = TemplateParser(settings)
        stats = parse_log(args.log, args.out_dir, parser, max_lines=args.max_lines)
        print(json.dumps(asdict(stats), indent=2))
    elif args.command == "sessionize":
        from logad.sessionize import SplitFractions, sessionize_hdfs

        summary = sessionize_hdfs(
            args.events, args.labels, args.out_dir, SplitFractions(args.train, args.val)
        )
        print(json.dumps(summary, indent=2))
    elif args.command == "featurize":
        from logad.features import featurize_hdfs

        print(
            json.dumps(featurize_hdfs(args.sessions, args.out_dir, oov=not args.no_oov), indent=2)
        )
    elif args.command == "train":
        from logad.params import load_params
        from logad.train import train_hdfs

        model_settings = load_params(args.params).get("models")
        for r in train_hdfs(args.features, args.model_dir, args.scores, model_settings):
            kind = "SUPERVISED REFERENCE" if r.supervised else "unsupervised"
            print(
                f"{r.model:<17} {kind:<20} train={r.train_sessions:>7,} fit={r.fit_seconds:>6.1f}s"
                f"  val AP={r.val_average_precision:.4f}"
            )
    elif args.command == "train-deep":
        from logad.deeplog import train_deep_hdfs  # PyTorch: install with ml[train]
        from logad.params import load_params

        r = train_deep_hdfs(
            args.sessions, args.model_dir, args.scores, load_params(args.params).get("deeplog")
        )
        print(
            f"{r.model:<17} {'unsupervised':<20} train={r.train_sessions:>7,}"
            f" fit={r.fit_seconds:>6.1f}s  val AP={r.val_average_precision:.4f}"
        )
    elif args.command == "kaggle-bundle":
        from logad.kaggle import bundle_sessions

        info = bundle_sessions(args.sessions, args.out)
        print(f"wrote {info['path']}: {info['sessions']:,} sessions, {info['bytes']:,} bytes")
        print(f"labelled sessions per split: {info['labelled']} (test: none, by design)")
        print(f"sha256 {info['sha256']}")
    elif args.command == "kaggle-train":
        from logad.kaggle import train_here

        metrics, archive = train_here()
        print(json.dumps(metrics, indent=2))
        print(f"{archive}: {archive.stat().st_size:,} bytes")
    elif args.command == "import-external":
        return _import_external(args)
    elif args.command == "evaluate":
        from logad.evaluate import evaluate_hdfs

        _default_stage_outputs(args)
        reports = evaluate_hdfs(
            args.scores,
            args.summary,
            args.out_dir,
            args.benchmark,
            args.figure,
            latency_path=args.latency,
            model_dirs=args.model_dir,
        )
        for e in reports:
            low, high = e.test_f1_ci95
            print(
                f"{e.model:<17} threshold={e.test.threshold:<10.4g} test P={e.test.precision:.3f}"
                f" R={e.test.recall:.3f} F1={e.test.f1:.3f} [{low:.3f}-{high:.3f}]"
                f" AP={e.test_average_precision:.4f}"
                + ("  (SUPERVISED REFERENCE)" if e.supervised else "")
            )
        _track(args, reports)
        print(f"wrote {args.benchmark}")
    elif args.command == "export-onnx":
        from logad.export import export_hdfs  # PyTorch and onnx: install with ml[train]

        report = export_hdfs(
            args.pca, args.deeplog_dir, args.features, args.sessions, args.out_dir, args.report
        )
        for name, parity in report.items():
            verdict = "same answers" if parity["passed"] else "DIFFERENT"
            print(f"{name:<8} {verdict}: {parity['onnx_bytes']:,} bytes of ONNX")
    elif args.command == "bench":
        from logad.latency import bench_hdfs  # PyTorch: install with ml[train]

        timings = bench_hdfs(
            args.pca,
            args.deeplog_dir,
            args.onnx_dir,
            args.sessions,
            args.out,
            logbert_dir=args.logbert_dir,
        )
        for t in timings["timings"]:
            print(
                f"{t['model']:<8} {t['runtime']:<13} {t['case']:<32}"
                f" p50={t['p50_ms']:>8.3f} ms  p95={t['p95_ms']:>8.3f} ms"
                f"  {t['per_item_us']:>8.2f} us/item"
            )
        print(f"wrote {args.out}")
    elif args.command in ("register", "fetch-model"):
        from logad import registry
        from logad.tracking import server_is_up, tracking_uri

        uri = tracking_uri()
        if uri is None or not server_is_up(uri):
            print(
                "MLflow is not reachable: start it with `task up PROFILES=ml` (MLFLOW_TRACKING_URI)"
            )
            return 1
        if args.command == "register":
            onnx_dirs = args.onnx_dir or list(ONNX_DIRS)
            found = registry.candidates(registry.load_evaluation(args.evaluation), onnx_dirs)
            registry.require_parity(args.parity, found)
            versions = registry.register(found, uri=uri, model_card=args.model_card)
            print(registry.summary(versions, found))
        else:
            got = registry.fetch(args.alias, args.dest / args.alias, uri=uri)
            print(
                f"{args.alias}: version {got.version}, {got.tags['title']} ({got.path});"
                f" alert when score >= {got.threshold:g}"
            )
    elif args.command == "export":
        return _export_shop(args)
    elif args.command == "training-data":
        return _training_data(args)
    elif args.command == "retrain":
        return _retrain(args)
    elif args.command == "promote":
        return _promote(args)
    elif args.command == "chaos-eval":
        return _chaos_eval(args)
    elif args.command == "record-behaviour":
        return _record_behaviour(args)
    elif args.command == "train-shop-windows":
        return _train_shop_windows(args)
    elif args.command == "register-shop-windows":
        from logad import shop_windows

        return _register_shop(args, shop_windows.register, shop_windows.REGISTERED_MODEL)
    elif args.command == "train-shop-traces":
        return _train_shop_traces(args)
    elif args.command == "register-shop-traces":
        from logad import shop_traces

        return _register_shop(args, shop_traces.register, shop_traces.REGISTERED_MODEL)
    elif args.command in ("gate", "benchmark"):
        return _quality(args)
    elif args.command == "check-parse":
        from logad.reference import check_hdfs_parsing

        result = check_hdfs_parsing(args.sessions, args.templates, args.reference, args.out)
        print(
            f"grouping accuracy {result.grouping_accuracy:.4f} over {result.lines_compared:,} lines"
        )
        print(f"{result.our_templates} templates vs {result.reference_events} reference events")
        for merge in result.merges:
            print(f"  MERGE template {merge.key} '{merge.text}': {merge.parts}")
        for split in result.splits:
            print(f"  split {split.key} '{split.text}': {split.parts}")
    return 0
