# 51. The dashboard's reads: the API's view of other services' tables, and keyset pages

- **Status:** Accepted
- **Date:** 2026-12-22

## Context

Task 6.3 (b) gives the dashboard its data: service health, scores over time, templates, anomalies, and incidents with their timeline and sample logs. All of it is in platform-db, in the schemas of the services that write it:

- log-ingestor's `log_events` and `log_templates`;
- the detector's `detector`;
- the correlator's `incidents`.

The API's role reads them and changes none of them (ADR 0047).

Three things shape the design.

**The API's image.** The detector's code brings its model runtime (onnxruntime, NumPy). The API needs none of it, and should not have to be rebuilt when the detector changes.

**Lists that grow at the top.** Anomalies and incidents arrive while someone is paging through them, newest first.

**The lines' own time.** The detector judges the times the services wrote. Measured on the laptop on 2026-12-22, the newest scored minute is 2026-12-21 23:11, a day old. A default span counted back from today would show nothing.

Measured on the laptop on 2026-12-22:

- 502,528 log lines;
- 25 templates;
- 1,146 scored service-minutes, for 3 services;
- 522 anomalies;
- 32 incidents, 88 incident events, at most 85 anomalies in one incident.

## Decision

### The other services' tables, described by the API

**`sources.py` describes the columns the API reads, table by table.** It imports none of the services' code.

- The API never creates or migrates these tables; its role could not.
- `test_sources.py` checks every column against the table its service defines: name, SQL type, null or not, primary key. Each service already tests that its migrations make exactly its definitions. So the chain reaches the real tables.
- A column a new query needs goes into `sources.py` first, and its test then says whether that column really exists.

### The routes

Every route is for any signed-in user (`Depends(signed_in)`): the demo viewer reads as much as the admin. They are GETs:

| Route                      | What it gives                                                                                                                                                                                                                            |
| -------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `/health`                  | The newest scored minute, with every service's score, threshold and verdict in it; the newest log line's time; the open incident, if any.                                                                                                |
| `/scores`                  | Each service's scores over a span, for the chart with its threshold line. Unless asked, the hour up to the newest scored minute; at most 7 days. Optional `service`.                                                                     |
| `/templates`               | Every template, by ID, with when it was first seen and its lines in a span. Unless asked, the 24 hours up to the newest line's minute; at most 7 days.                                                                                   |
| `/anomalies`               | Newest first. Filters: `service`, `kind`, `since`, `until`.                                                                                                                                                                              |
| `/incidents`               | Newest first. Filters: `status`, `severity`, `service`, `since`, `until`.                                                                                                                                                                |
| `/incidents/{incident_id}` | The incident, its timeline (with Discord's `notification`), its anomalies (the first 200), its services' 10 top templates in its span, its sample traces' lines (the first 100), and its services' error and fatal lines (the first 20). |

**The newest minute.** Every minute in which anything was written, the detector scores every service it knows, a silent one too. So the services of the newest minute are the current ones. Finding that minute is one step down the primary key.

**An incident's span** runs from its start to its last anomaly's end, both included. A trace's end is its last line, so that line must be in.

### Keyset pages

A list comes `limit` rows at a time: 50 unless asked, at most 200. It also gives `next`, the cursor to send back as `cursor`, or null after the last page.

- The cursor is the base64url JSON of the last row's sort key. A page asks for `limit + 1` rows, and knows from the extra row whether another page exists.
- The sort keys are unique:
  - anomalies: `(start_at, anomaly_id)` descending;
  - incidents: `(started_at, incident_id)` descending;
  - templates: `template_id` ascending.
- The next page is a row comparison, `(start_at, anomaly_id) < (:t, :id)`. Postgres serves it from the `start_at` or `started_at` index.
- A cursor is only a position, not a secret and no permission. One that does not decode to the list's own key is a 422 "cursor not valid".

### Times

- Spans are `[since, until)`: since included, until not.
- A time must carry its offset (`2026-12-21T10:00:00Z`). One without could be in any zone, so FastAPI refuses it (422).
- Defaults count from the newest data in the lines' time. Only with no data at all do they count from now.
- Every time is answered in UTC.

### Score bins

A span longer than 6 hours comes in bins of several minutes, so that a chart gets at most 360 points per service:

- the step is `ceil(minutes / 360)` whole minutes;
- Postgres's `date_bin` counts the bins from since's minute;
- a bin has its minutes' highest score and highest threshold, whether any of them alerted, and their lines and errors added up.

A spike stays visible however long the span.

### Errors

- 401: not signed in.
- 404: an unknown incident.
- 422: a bad parameter, cursor or span. A bad parameter gets FastAPI's list of errors; a bad cursor or span gets a sentence. Task 6.5 gives every error one shape.

### Measured

Measured through the API on 127.0.0.1, signed in as the demo viewer, on the laptop's data on 2026-12-22. Each figure is the second request:

| Request                                | Time       | Size        |
| -------------------------------------- | ---------- | ----------- |
| `/health`                              | 23 ms      | 620 B       |
| `/scores`, the default hour            | 18 ms      | 28 KB       |
| `/scores`, 18 hours (3-minute bins)    | 13 ms      | 60 KB       |
| `/templates`, the default day          | 32 ms      | 3.7 KB      |
| `/templates`, 7 days (every line)      | 80 ms      | 3.8 KB      |
| `/anomalies`, 50 / 200 rows            | 26 / 17 ms | 26 / 152 KB |
| `/incidents`                           | 12 ms      | 13 KB       |
| `/incidents/{id}`, a critical incident | 21 ms      | 13 KB       |

## Consequences

- Each dashboard page has its route, and paging stays correct while anomalies and incidents keep arriving.
- A change to a column in another service also needs `sources.py` changed. Its test fails until it is.
- No list gives a total. "Page 3 of 10" would need a count over every matching row on each request. The dashboard offers "more" instead.
- Templates come by ID only. Sorting them by lines would mean counting every template before the first page. All 25 fit on one page, and the dashboard can sort them.
- Counting templates over 7 days walks that week's entries in the `(template_id, time)` index: 80 ms for half a million lines, and more as volume grows. That is why spans stop at 7 days.
- Times the dashboard sends need their zone. The dashboard sends UTC.

## Alternatives considered

- **Import the services' `store` modules.** One description of each table, but the API's image would carry the detector's model runtime and the correlator's code. The API would also be rebuilt for their every change.
- **Reflect the tables at start** (`autoload_with`). Nothing to keep in step, but the database must be up before the app can be built. A column renamed in another service would surface as a failing query in production, not as a failing test.
- **Views in the `api` schema.** The API owns `api` and could create views over the other tables. But Postgres refuses to drop a column that a view uses. A view of the API's would then block another service's own migration.
- **OFFSET pages.** Simpler cursors, but each new anomaly at the top pushes the page boundary down, so the next page shows a row again. Its cost also grows with the offset.
- **Raw minutes for the chart.** Seven days of 3 services is 30,000 rows, about 3 MB of JSON, more points than a chart is wide.
