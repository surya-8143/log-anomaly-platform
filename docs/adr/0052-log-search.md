# 52. Log search over HTTP: GET /logs

- **Status:** Accepted
- **Date:** 2026-12-22

## Context

Task 6.3 (c) asks for log search with filters, keyset pagination and Postgres full-text search. The dashboard needs it in two places (task 7.2):

- the **Live Logs** page: the newest lines, filtered;
- a click on a trace: that request's lines across every service, in the order they were written.

log-ingestor indexes `log_events` four ways:

- the primary key `(time, event_id)`;
- `(service, time)` and `(template_id, time)`;
- `trace_id`, partial;
- since ADR 0050, `GIN (to_tsvector('simple'::regconfig, message))`.

The table is partitioned by day.

Measured on the laptop on 2026-12-22: 502,528 lines and 25 templates. The commonest template, "request completed", has 352,305 lines; the rarest, "orders stopping", has 3.

## Decision

**`GET /logs`**, for any signed-in user, with keyset pages as in ADR 0051.

**What it filters on:**

| Parameter        | What it matches                                                                  |
| ---------------- | -------------------------------------------------------------------------------- |
| `q`              | Full text in the message, 1 to 200 characters                                    |
| `service`        | One service                                                                      |
| `severity`       | One or more of debug, info, warn, error, fatal (`severity=error&severity=fatal`) |
| `trace_id`       | One request                                                                      |
| `template_id`    | One template                                                                     |
| `since`, `until` | A span, `[since, until)`                                                         |
| `order`          | `newest` (the default) or `oldest`                                               |

The filters combine with AND.

**Full text.** `q` goes to `websearch_to_tsquery('simple'::regconfig, :q)`:

- every word must be there;
- `"a phrase"` must be there in that order;
- `or` gives alternatives, and `-word` excludes one.

It never fails on odd input: `((` finds nothing. Words match whole and in any case, never by stem. The query spells log-ingestor's index expression exactly, with the configuration as a constant, `'simple'::regconfig`. A bound value would not be the same expression, and the index would not be used. A test runs `EXPLAIN` on the API's own query and checks that it uses the index.

**Order and pages.**

- Lines come by `(time, event_id)`: descending for `newest`, ascending for `oldest`. The event ID breaks ties between two lines of one microsecond.
- The next page is a row comparison on that key.
- It also gets a plain bound, `time <= :t` (or `>=`). Postgres cannot prune partitions from a row comparison, but it can from the plain bound, so a page skips the days it cannot reach. A test checks the plan.

**No default span.** A search covers every retained day, so a trace's lines are found whatever its day. That costs nothing here: the newest page of any filter is an index range, read backwards until the page is full.

**Measured** through the API on 127.0.0.1, on the laptop's data on 2026-12-22. Each figure is the second request, with 50 lines a page unless noted:

| Search                                        | Lines | Time                                   |
| --------------------------------------------- | ----- | -------------------------------------- |
| No filter                                     | 50    | 13 ms                                  |
| `q=completed` (352,305 lines match)           | 50    | 16 ms                                  |
| `q=request`, oldest first                     | 50    | 16 ms                                  |
| `q=stopping` (10 lines in all)                | 10    | 13 ms                                  |
| `q="payment declined"`                        | 50    | 16 ms                                  |
| `q=error` and `service=shop-orders`           | 50    | 21 ms                                  |
| `q=payment -declined`, `limit=200`            | 200   | 23 ms                                  |
| `severity=error&severity=fatal`               | 50    | 21 ms                                  |
| One trace, oldest first                       | 8     | 32 ms                                  |
| 30 pages in a row of `q=cart`, 200 lines each | 6,000 | 12 ms first, 43 ms slowest, 21 ms mean |

## Consequences

- One route serves both the Live Logs page and a trace's lines.
- A page deep in the data costs what the first one costs.
- Only whole words are found: `pay` does not find "payment", and `decline` does not find "declined". Log messages are fixed texts, and the template catalog shows their words.
- Only the message is searched. A line's attributes, such as an order ID or a status code, are not. They come back with each line, and could be searched after a later migration of log-ingestor.
- No total count, as for every list (ADR 0051).
- The API's query must keep spelling the index expression exactly. Its test fails if it stops using the index.

## Alternatives considered

- **`ILIKE '%word%'`.** It finds substrings, but no index serves it. Every line of the span would be read, about a second per day of lines (ADR 0050).
- **`plainto_tsquery`.** It is as safe, but it only ANDs words: no phrases, no `or`, no `-word`.
- **`to_tsquery`.** It has every operator, but it raises an error on input such as `((` or `a &`. The API would then have to parse what people type, or answer 500.
- **A default span**, such as the last hour. It would bound every query, but a click on an older trace would find nothing. The indexes make the bound unneeded.
- **OFFSET pages.** New lines arrive at the top all the time, so each page would repeat the end of the one before (ADR 0051).
