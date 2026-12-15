# 3. Drain3 for log parsing, Polars + Parquet for data, chronological splits

- **Status:** Accepted
- **Date:** 2026-12-12

## Context

Anomaly models do not work on raw text. Each log line must become a **template ID** ("what kind of event is this?") with the variable parts (block IDs, IPs, sizes) removed. The same parser has to run in two places:

- offline, over 11 million HDFS lines, to build training data;
- online in the `log-ingestor` (Phase 4), one line at a time, as logs stream in.

The offline data (11 M lines, 575 k sessions) has to fit comfortably in 16 GB of RAM, and the train/test split has to give an honest estimate of how the models do in production.

## Decision

1. **Parse with Drain via the Drain3 library**, after regex **masking** of block IDs, IP:port pairs, file paths and numbers, with a **high similarity threshold (0.9)** and depth 4. The masks and settings live in `logad.parsing` and are imported by both the pipeline and the ingestor. (Since ADR 0025 they live in `libs/log-templates`, package `log_templates`, so the ingestor does not install the ML stack.)
   - The common setting (similarity 0.5, no path mask) was measured and rejected. It merged the normal `... terminating` event with `... Interrupted.`, which occurs only in anomalous blocks (see [docs/results/hdfs-parsing.md](../results/hdfs-parsing.md)).
   - Principle: **mask every variable part, then let Drain merge only near-identical messages.** A loose threshold that "absorbs" unmasked variables also absorbs real differences.
2. **Process data with Polars and store it as Parquet** (zstd-compressed). Lines are streamed from the raw file and written in batches of 500 k rows, so memory stays flat.
3. **Split sessions chronologically** by start time (60 % train, 20 % validation, 20 % test), never randomly. Thresholds are tuned on validation; test is used once, for the reported numbers.

## Consequences

- **Online and offline see the same templates:** Drain is single-pass and needs no retraining, and Drain3 can persist its state (Phase 4).
- **Templates can still change late:** Drain may generalise a template after it was first created, so template text is stored separately (`templates.parquet`) and only the stable template ID goes on each line.
- **New variable fields need a mask:** with a 0.9 threshold, an unmasked variable (a new ID format, say) produces one template per value instead of being generalised. The template count in `parse_stats.json` and the reference check make this visible. The shop's own logs (Phase 3) will need masks for UUIDs and trace IDs.
- **Drain3 never routes on a message's last token** (its `tree_search` stops before it), so no tree depth can separate messages that differ only in their last word. Only the similarity threshold can.
- **Drain3 is unmaintained:** its last release was 0.9.11 in July 2022. It is small and pure Python, and `logad.parsing` wraps it behind our own API, so it can be replaced or vendored without touching callers.
- **Lower scores than random splits:** a chronological split usually scores lower than the random splits seen in some papers. That is the honest number, and it should be noted next to any published comparison.
- **mypy:** drain3 has no type hints, so it is excluded from mypy's missing-import check; the wrapper is fully typed.

## Alternatives considered

- **Regex-only templates (hand-written):** exact for HDFS, but does not generalise to the shop's own logs and teaches nothing about log parsing.
- **Other parsers (Spell, IPLoM, LogPPT, LLM-based parsing):** Drain is consistently among the most accurate and fastest on Loghub benchmarks, and it is online. LLM parsing would break the $0 / no-external-LLM rule.
- **pandas:** familiar, but list columns (template sequences) are slow Python objects and memory-hungry at 11 M rows; Polars stores them natively and runs multi-threaded.
- **CSV:** larger, slower and untyped; Parquet keeps the schema and is about 10× smaller.
- **Random split:** leaks future behaviour into training and overstates results.
