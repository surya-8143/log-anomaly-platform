# 55. Incident events on events.live, from the correlator's outbox

- **Status:** Accepted
- **Date:** 2026-12-22

## Context

Task 6.4 asks for the API's WebSocket, `/ws/live`, which forwards `events.live` to the dashboards. The dashboard uses it to show things as they happen (Phase 7):

- **Live Logs** shows each new line.
- **Overview** shows new anomalies and incidents.
- **Chaos Lab** shows a fault being detected, with a time-to-detect timer.

The topic exists. ADR 0023 creates `events.live` with 1 partition, 1 hour of retention and 64 MiB at most. ADR 0027 planned a Phase 5 writer for it, but none was built: nothing writes the topic today.

Two of the three things the dashboard needs are already on topics: `logs.parsed` (lines) and `anomalies` (the detector's verdicts). The third exists only in platform-db: the correlator's incident events (`opened`, `escalated`, `resolved`, ADR 0041). The Discord notifier sends them from an outbox, `incident_events` itself (ADR 0042).

On 2026-12-22 the user chose:

- the correlator writes its incident events to `events.live`;
- the API reads `logs.parsed` and `anomalies` directly, with no copies in Kafka, and one Kafka reader per API process sends each dashboard what it asked for.

This ADR is the correlator's half. The API's half comes in task 6.4 (b).

## Decision

**The message** (`contracts/events.live.schema.json`, `IncidentEvent`) holds:

- `event_id`: the event's number in `incident_events`. It is at most 2^53 - 1, so JavaScript holds it exactly.
- `kind`, `severity` (the incident's when the event happened) and `at` (the correlator's clock).
- `incident`: the incident as it is when the message is sent, with the same fields as the API's `/incidents` gives. A dashboard can show it without another request.

The Kafka key is `incident_id`. Later kinds of message on this topic, such as faults, will get their own schema and a Kafka header `kind`, as progress markers do (ADR 0040). An incident event has no kind header.

**An outbox, as for Discord.** `incident_events.published_at` (migration 0003) is null until `events.live` has confirmed the event. A partial index on the null rows keeps finding them cheap. The migration marks the events stored before it as handled without sending them: they are history, not live news. Discord's outbox is unchanged and separate: an event can be live and not yet on Discord, or the other way round.

**The publisher** (`live.py`) is a chore of the correlator's loop, like the notifier:

- It wakes when a batch has stored events, and at start, to send what a crash left behind.
- Each round reads at most 500 events, oldest first, and sends them with an idempotent producer (`linger.ms` 5).
- It waits for the topic to confirm all of them (at most 30 s), then marks them.
- Events stay in order: an incident's events share a key, and the topic has one partition, so every event keeps its place.
- **At least once:** a crash between the confirmation and the mark sends the events again. Readers drop repeats by `event_id`.
- **Crash-only,** as for the anomalies topic (ADR 0037). An event the topic refuses or does not confirm raises `PublishError`, and the correlator stops. Compose starts it again, and the events are still in the outbox. The topic is on the Redpanda the correlator reads from, so the correlator could not carry on without it anyway.
- **The topic must exist** at start (`TopicError`), as the anomalies topic must. `LIVE_TOPIC` names it (default `events.live`).

**No expiry,** unlike Discord's one hour. An event waits in the outbox only:

- until the end of the loop round that stored it;
- or across a crash or a Kafka outage, after which the correlator restarts and sends it.

Its `at` says how old it is. `events.live` keeps an hour; the API starts reading at the newest message (6.4 b). The WebSocket is for what happens now; the history comes from `GET /incidents`.

The metric `correlator_live_events_total` counts the events the topic confirmed.

## Consequences

- An incident event reaches `events.live` within the loop round that stored it, a few milliseconds after the batch, in the order of `event_id`.
- The message carries the incident as it is when sent. If events were sent late together, an `opened` message can show the incident already escalated or resolved. Its own `kind`, `severity` and `at` stay those of the moment it happened.
- The correlator now writes to Kafka as well as reading from it. A Kafka outage stopped it before too.
- Repeats can happen after a crash; dashboards drop them by `event_id`. The service test checks a resend after a simulated crash.
- `test_live.py` checks the publisher with a fake producer:
  - order and keys, and each message keeping the contract;
  - marks only after confirmation;
  - nothing marked when the topic refuses or times out;
  - a full queue waited out;
  - chunks of 500.
- `test_service.py` checks against a real Redpanda:
  - the events arrive in order;
  - events made while the correlator runs wake the publisher;
  - a missing live topic stops it at once;
  - the outbox is resent after a restart.

  Ten planted bugs were all caught. The first try missed one: events made while running were not woken. That led to the second test.

## Alternatives considered

- **The API polls `incident_events`.** About a second later, and a poller per API process. Not what the user chose.
- **Postgres `LISTEN`/`NOTIFY` from the correlator.** It keeps nothing for a reader that was away, and needs a connection held open per API process. The topic exists for this.
- **Send first, then store.** An event could be live but never stored. The incident's history would then disagree with what the dashboards showed.
- **Send without waiting for the confirmation.** Faster, but an event lost in flight would never come back: at most once.
- **Copy logs and anomalies into `events.live` too.** Every line would be written to Kafka twice, and three services would change. The user chose to have the API read those topics directly.
