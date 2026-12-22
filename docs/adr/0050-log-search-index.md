# 50. Log search: a full-text index on log_events, added by log-ingestor

- **Status:** Accepted
- **Date:** 2026-12-22

## Context

Task 6.3 asks for log search in the platform API, with filters, keyset pagination and Postgres full-text search.

The lines live in `public.log_events`, which log-ingestor owns and partitions by day (ADR 0026, ADR 0028). The API's role can read the table but never change it (ADR 0047), so an index can come only from log-ingestor's own migrations.

Measured on the laptop's platform-db on 2026-12-22:

- 502,528 lines over 4 days, in 275 MB including the existing indexes;
- the busiest day had about 218,000 lines;
- a message is 16 bytes on average, because the rest of a line is in its attributes.

On 2026-12-22 the user chose that log-ingestor adds a full-text index, rather than searching without one over short time windows.

## Decision

**Migration 0002 of log-ingestor** creates `ix_log_events_message_search`: `GIN (to_tsvector('simple'::regconfig, message))`, on the partitioned parent. Postgres builds it on every partition, and every partition made later (`PARTITION OF log_events`) gets it too.

**The 'simple' text search configuration:** words in lower case, with no stemming and no stop words. Log messages are not prose. An order ID, an error code or a service name must match as it is written, and "declined" must not also match "decline".

**A search must use the same expression** to use the index:

```sql
to_tsvector('simple', message) @@ websearch_to_tsquery('simple', :typed)
```

`websearch_to_tsquery` takes what a person types: words, `"a phrase"`, `OR` and `-word`. It never fails on odd input; `((` simply finds nothing.

**Then ANALYZE.** Postgres knows how often a word occurs only from statistics of the indexed expression, which `ANALYZE` collects. Right after the index was built on the laptop, before any `ANALYZE`, a newest-first search for a rare word (`payments`, 70 lines) took 4.3 s. Postgres had walked backwards through every line by time and tested each one. After `ANALYZE log_events`, the same search used the index and took 0.6 ms. So the migration runs `ANALYZE log_events` after creating the index. New partitions are analyzed by autovacuum as they fill.

**Measured** after the migration on the laptop:

- the index is 1.9 MB for all 502,528 lines, and building it took about 2.6 s, Python's start-up included;
- newest-first searches, `LIMIT 50` over every day, took between 0.47 ms (`completed`) and 5.5 ms (`cart added`).

## Consequences

- Searching all retained days stays fast, at a disk cost of roughly 0.4 % of the table.
- Each insert also updates the GIN index. GIN batches its updates in a pending list (`fastupdate`), so the ingestor's batches hardly notice.
- The API's search must spell the expression exactly so; a test in log-ingestor checks that a search written the API's way uses the index.
- The API's role can now search, but still cannot change the index or the table.
- Only `message` is searched. Attributes such as order IDs in JSON are not, unless a later migration adds them.

## Alternatives considered

- **No index, with search limited to short windows** (offered to the user). Nothing changes in log-ingestor, but a search computes every line's words on the fly, about a second per day of lines, and cannot cover the retained week.
- **`pg_trgm` trigram index.** It gives substring and fuzzy matching, but it needs an extension, and the index is several times larger than a word index. Whole-word search suits log messages.
- **The 'english' configuration.** Its stemming and stop words help prose. For logs, they make IDs and codes match loosely, or not at all.
- **A stored `tsvector` column.** It would cost one more column in a table of half a million rows a few days old. An expression index gives the same plans without one.
