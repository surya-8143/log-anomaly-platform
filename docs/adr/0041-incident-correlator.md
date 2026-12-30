# 41. The incident correlator: one incident at a time, resolved by the detector's progress

- **Status:** Accepted (since ADR 0109 it asks itself where to read on)
- **Date:** 2026-12-21

## Context

The detector raises one anomaly per unusual service-minute and one per unusual request (ADR 0036). A single fault gives many:

- a database outage of two minutes makes shop-orders' minutes alert;
- shop-storefront's minutes alert too, because it calls shop-orders;
- every failed request is a trace anomaly of its own.

That is tens of anomalies, sometimes hundreds. People need one alert per problem, and the evaluation (task 5.6) counts faults found, not anomalies.

The plan says: "Anomalies within 60 s of each other are grouped into one incident (severity, affected services, top templates, sample logs). An incident auto-resolves after 3 normal windows." The two halves do not fit. An anomaly 2 minutes after the last one is outside the 60 s, yet the incident is still open, because it needs 3 normal minutes to resolve.

On 2026-12-21 the user chose two things:

- **one incident across services,** not one per service;
- **resolution by the detector's progress markers** (ADR 0040), not by the wall clock or by reading the detector's tables.

## Decision

**A new service, `services/correlator`, reads the `anomalies` topic and keeps one incident open at a time, across services. Every anomaly that comes while it is open joins it. It resolves once the detector has judged 3 minutes past the end of its latest anomaly and found nothing new.**

**Grouping**

- The first anomaly opens an incident. Its ID is that anomaly's ID, so reading the topic again gives the same incidents.
- While it is open, every anomaly joins it, whatever its service.
- It resolves when a progress marker's `judged_until` reaches its latest anomaly's end plus `RESOLVE_AFTER_S` (180 s). The latest end is the maximum: anomalies do not always come in time order.
- The next anomaly opens a new incident.
- In effect, **anomalous minutes with fewer than 3 normal minutes between them are one incident.** A property test checks exactly that.

**Resolution in the lines' own time**

- `judged_until` is kept as the latest marker's. A marker behind it, as the first one after a detector restart can be, changes nothing.
- A detector that is behind sends no marker past what it has not judged, so an incident never resolves while its anomalies are still on their way. A stopped detector or pipeline sends no markers at all, so its incident stays open.

**Severity, which only rises**

- **critical:** a service went silent (the model judged a minute in which it wrote no line unusual), or the alerting minutes of two services had error lines;
- **major:** an anomaly with error lines;
- **minor:** anything else: unusual requests or volumes, no errors.

A request's error lines do not say which service wrote them, so only minutes count towards "two services".

**Events:** `opened`, `escalated` (the severity rose) and `resolved`. They are what the Discord notifier (task 5.5 c) sends on.

**What an incident records**

- its anomalies' earliest start and latest end, in the lines' time;
- the detector's `detected_at` for its first anomaly, and the correlator's own `opened_at` and `resolved_at`;
- its services in the order they first alerted, and which went silent or had errors;
- its counts of minutes and requests;
- its unseen keys, ranked by lines (the plan's "top templates");
- its first 5 anomalous trace IDs (the plan's "sample logs": the lines are in platform-db under those IDs).

**Storage:** platform-db's own schema `incidents`, with its own Alembic version table, like the detector's (ADR 0036):

- **`incidents`:** each incident as it is now, written again when it changes. A partial unique index allows only one open.
- **`incident_anomalies`:** every anomaly taken, with the incident it opened or joined.
- **`incident_events`:** each event, in order.

**The service** works like the detector (ADR 0037):

- An advisory lock lets one copy run.
- The topic's partition is assigned by hand, and a topic with more than one partition is refused at start. With several partitions, a marker could pass the anomalies it covers (ADR 0040).
- At start it loads the open incident.
- Per batch:
  - anomaly IDs already stored are dropped as repeats (the topic delivers at least once), and so are repeats within the batch;
  - the rest go to the pure core (`correlate.py`) in the topic's order, with the markers;
  - the changes are written in one transaction;
  - then the batch is marked as read.
- A crash in between makes the batch come again, and its anomalies are then repeats.
- Messages that break their contract are counted and skipped.
- Any database or Kafka error stops it (crash-only).
- **`START_FROM` defaults to `latest`.** A correlator started for the first time does not turn a week of old anomalies into incidents, and later into alerts.

Compose runs it in the profile `detector` (128 MB), with metrics on port 8140.

## Consequences

- **A replay of the topic gives the same incidents:** the same IDs, members, times and severities. Only the wall-clock stamps differ.
- **Two problems at the same time become one incident.** chaos-controller runs one fault at a time (ADR 0030), so the evaluation is not affected. A bigger system would group by its call graph (the plan's extra "root-cause ranking").
- **Every incident lasts at least 3 minutes past its last anomaly,** plus the detector's own delay. Time-to-resolve in task 5.6 includes them.
- **Flapping:** a problem that alerts about every 4 minutes opens a new incident each time. The notifier's rate limit (task 5.5 c) is the guard. A longer `RESOLVE_AFTER_S` would be the fix.
- **An incident stays open while the detector or the pipeline is down.** No one can say it is over, so the dashboard should show how long ago its last anomaly was.
- **The tests:**
  - **Core:** grouping, severity and each rise, resolution and its boundary, the restart.
  - **Property test:** minutes with fewer than 3 normal minutes between them are one incident.
  - **Store (Postgres):** a row loads back as the same incident. A batch is stored whole or not at all. Two open incidents are refused.
  - **Loop (fakes):** stored before marked as read; repeats; broken messages; failures.
  - **End to end (Redpanda and Postgres):** the incidents the core makes of the same topic; a restart that carries on and drops repeats; the topic checks.

## Alternatives considered

- **One incident per service:** a fault in shop-orders would also open one for shop-storefront, its caller. That means two or three alerts per fault, which the evaluation would have to merge back.
- **The plan's "within 60 s of each other":** it does not fit "resolves after 3 normal windows" (see the context). It also depends on when anomalies arrive, and a detector catching up on a backlog sends them all at once.
- **Resolve by the wall clock, or by reading `detector.window_scores`:** see ADR 0040, which chose the markers for this.
- **Store only the links and rebuild the open incident from its anomalies at start:** every restart would read all of them. The incident's row already holds everything the core needs.
- **Severity from the scores** (score over threshold): each service has its own PCA model, so scores do not compare across services. Errors and silence are what the person on call cares about.
