# 7. Data contracts with pandera, property tests with Hypothesis

- **Status:** Accepted
- **Date:** 2026-12-14

## Context

The pipeline's stages pass Parquet files to each other: events, templates, sessions, features, scores. What each file must look like (column types, which IDs are unique, which splits exist) was only implied by the code. If one stage breaks it, the next stages usually still run, and the damage shows up much later as a slightly worse model.

The parser tests were all example tests: one input someone thought of, one expected output. Masking has four regular expressions that interact, and the tricky inputs are the ones nobody thinks of.

## Decision

1. **pandera schemas for every Parquet output** (`ml/src/logad/schemas.py`). Each stage checks the table it is about to write, and collects every failure into one report (`lazy=True`). A broken table therefore never reaches disk.
   - **Types:** every column's exact type; extra columns are rejected (`strict`).
   - **Rules:**
     - Unique IDs.
     - Block IDs look like `blk_<n>`.
     - A session's length equals its number of template IDs, and its start is not after its end.
     - Train, then validation, then test sessions in time.
     - Count columns are `T<n>` or `OOV`.
     - Scores are finite and cover only validation and test.
   - The schemas describe each table as Polars reads it back, e.g. timestamps in milliseconds.
   - pandera is a runtime dependency of `logad`, because the pipeline validates itself. It does not pull in pandas.
2. **Hypothesis property tests for the parser** (`ml/tests/test_parsing_properties.py`). These are rules that must hold for any input:
   - Masking is idempotent, and no standalone number survives it.
   - Messages that differ only in values get one template.
   - `match()` never learns.
   - The same input gives the same template IDs.
   - Header parsing round-trips.
   - Block IDs are distinct, in order of first mention.
   - **Profiles** (`ml/tests/conftest.py`):
     - `dev` (default): new random examples on every run, so local runs keep exploring.
     - `ci`: more examples, the same ones on every run, so a required check never fails by chance.
   - A failure Hypothesis finds is pinned with `@example`, so every later run checks it.

## Consequences

- A stage that produces a bad table fails at once, with a report naming the column, the rule and the failing values. On the full dataset validation adds about 3 seconds per run.
- Test data written by hand must now match the real formats. Three tests built `split` as plain text or used microsecond timestamps; they now use the real types.
- The events table is checked in batches of 500,000 lines, so `line_id` uniqueness is checked within a batch. Across batches it holds by construction: the ID is the line number.
- **What Hypothesis found:** `"/+0/0"` masked to `"/<NUM>/<NUM>"`, and masking that again gave `"<PATH>"`. A path segment could not contain `+`, but a number could start with one, so `/data/+1/x` and `/data/2/x` masked differently. The PATH rule now allows `+`. No line of HDFS_v1 contains a `+`, and a full re-run gave identical events, templates and sessions, so the published results are unaffected.

## Alternatives considered

- **Hand-written Polars checks (`assert ...`):** no extra library, but each rule needs its own error message, and the first failure hides the others.
- **Great Expectations:** built for data teams, with suites, stores and data docs. Too heavy for five files, and built around pandas and SQL.
- **pydantic models per row:** clear, but checking 11 million Python objects would add minutes to every run.
- **Only the Parquet schema (pyarrow):** catches wrong types, but not rules such as "length equals the number of template IDs".
- **Validating on read instead of on write:** a bug would be caught one stage later, after the bad file was written and hashed into `dvc.lock`.
