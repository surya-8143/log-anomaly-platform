# 25. The template parser in its own small library

- **Status:** Accepted
- **Date:** 2026-12-16

## Context

The masking rules and Drain3 settings that turn a log message into a template were tuned on HDFS in Phase 1 and live in `logad.parsing` (ADR 0003). The log-ingestor (task 4.3) must use the same code, so the ML pipeline and the live pipeline give the same message the same template.

Importing `logad.parsing` means installing `logad`, which brings matplotlib, MLflow, polars, pyarrow, scikit-learn, scipy and pandera. That is hundreds of MB in the ingestor's image, for code that needs Drain3 alone. Services are meant to stay small (CLAUDE.md: services get onnxruntime, not PyTorch).

## Decision

**The parser moves, unchanged, into a workspace library `libs/log-templates` (package `log_templates`), whose only dependency is Drain3.** `logad` depends on it, and so will log-ingestor.

- `logad/parsing.py` is removed, not kept as a second name. Its three importers now import `log_templates`.
- The parser's unit tests move with it (`libs/log-templates/tests/test_parser.py`). The Hypothesis property tests stay in `ml/tests/`, because they also use the HDFS helpers.
- The DVC `parse` stage depends on the library's folder, so a change to the parser still re-runs parsing.
- The move was checked by re-running the `parse` stage. Both output files came out byte-for-byte identical (same MD5), and DVC reports every later stage up to date.

## Consequences

- The ingestor's image gets the parser for the cost of Drain3, a small pure-Python package.
- One more package in the workspace: `libs/*` is found automatically by uv, pytest, mypy (`task lint`) and ruff.
- ADRs 0002 and 0003 name `logad.parsing`. Each now has a note pointing here.

## Alternatives considered

- **Install `logad` without its dependencies in the image** (`--no-deps`, plus Drain3): small, but if `logad.parsing` ever imported another package, the image would break only at run time.
- **Put the parser in `py-common`:** every service would install Drain3, including shop-orders, which never parses logs.
- **Make `logad`'s heavy dependencies optional extras:** a large change to the ML package's installs for one small module.
- **Keep `logad/parsing.py` as a re-export:** no churn for its three importers, but two names for one thing.
