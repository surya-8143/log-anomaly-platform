# 109. A reader asks for its place itself

- **Status:** Accepted (changes how [ADR 0037](0037-detector-service.md) and [ADR 0041](0041-incident-correlator.md) start reading)
- **Date:** 2026-12-30

## Context

The detector and the correlator assign their partitions by hand and let librdkafka, the Kafka client library, find out where to read on: it asks Redpanda how far the service's group has read.

On a new installation, the correlator never read a message. It was up, its health check was green, and its topic grew behind it. Its log had one warning:

> Failed to fetch committed offsets for 0 partition(s) in group "correlator": Broker: Not coordinator

What happened:

- Redpanda keeps these positions in a topic of its own, `__consumer_offsets`, and creates it when the first reader asks. For some tenths of a second after that, it answers "not coordinator", which means "not ready, ask again". The correlator asked 200 ms after the topic was created.
- librdkafka (2.16.0) reports that answer as a warning and never asks again. The partition stays assigned, and nothing is ever read from it.

Restarting the correlator helped, but with `START_FROM=latest` it then started at the newest message: the anomalies found until then never became an incident.

The moment is short: in five fresh starts of Redpanda it was never met again. So the tests have a relay between the service and a real Redpanda, `Unready` in `unready_testing.py`, which gives that answer to the first questions. Through it, both services went deaf every time.

## Decision

**Both services ask for their place themselves, and ask again until they get it.** `places()` in each `runner.py`:

1. It asks how far the group has read (`committed()`), which raises an error on "not coordinator".
2. On any Kafka error it writes a warning and asks again every 0.5 s. After 30 s the error stops the service, and Compose or Kubernetes starts it again.
3. If nothing is marked as read yet, it reads the partition's oldest and newest position and takes the one that `START_FROM` names.
4. It assigns the partitions at these positions, so librdkafka has nothing left to ask.

`auto.offset.reset` stays for a position that no longer exists, because its messages were deleted.

## Consequences

- A new installation starts reading as soon as Redpanda is ready. If Redpanda never gets ready, the service stops and says why, instead of looking healthy.
- The function is in both services, as the rest of their Kafka loops is. A change to one belongs in the other too.
- `Unready` knows one kind of question, in the versions 8 and 9 of its format. If a newer librdkafka uses another version, the tests stop with a message that says so.
- log-ingestor is unchanged. It joins its group first (`subscribe`), and Redpanda lets it join only once it is ready to answer about positions too. The library has the same weakness there, though: through the relay it went deaf as well.
- The API's live feed was never affected: it reads explicit positions from the start ([ADR 0056](0056-live-websocket.md)).

## Alternatives considered

- **Stop when the warning appears.** Compose would start the service again, and the second start would find Redpanda ready. But the warning arrives like any other passing Kafka error, which the services must survive, and the restart would show up as a crash.
- **Create `__consumer_offsets` with our topics,** in `create-topics.sh`. That is Redpanda's own topic, and creating it is not the same as being ready to answer.
- **Wait for a healthy Redpanda.** It was healthy. The topic does not exist until somebody asks.
- **Only the alert `IncidentsLate`.** It would have fired after some minutes, and somebody would have had to restart the correlator. The anomalies of that time would still be missing from the incidents.
- **Use `subscribe` as log-ingestor does.** Each of the two services is the only reader of its topic (ADR 0037, 0041), and a group would add its own delays when a service restarts.
