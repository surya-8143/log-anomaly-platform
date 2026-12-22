# correlator

Reads the detector's `anomalies` topic and groups the anomalies into incidents in platform-db ([ADR 0041](../../docs/adr/0041-incident-correlator.md)):

- **One incident at a time, across services.** The first anomaly opens it, and every anomaly that comes while it is open joins it: a fault in shop-orders also shows in shop-storefront, which calls it, and one incident tells that story.
- **It resolves in the lines' own time:** once the detector has judged 3 minutes past the incident's latest anomaly and found nothing new. The detector's progress markers on the topic say how far it has judged ([ADR 0040](../../docs/adr/0040-progress-markers-on-anomalies.md)). A detector that is behind or stopped never resolves an incident early.
- **Severity only rises:**
  - critical: a service went silent, or minutes of two services alerted with error lines;
  - major: an anomaly with error lines;
  - minor: anything else.
- **Events:** each incident's `opened`, `escalated` and `resolved` are logged (`incident opened` and so on) and stored in order.
- **Discord** ([ADR 0042](../../docs/adr/0042-discord-notifier.md)): with `DISCORD_WEBHOOK_URL` set, the stored events are posted to a Discord channel. Every event is stored before it is sent and marked once Discord has it, so an outage or a crash loses none.
  - **Rate limits:** at most one message every 5 s, with up to 10 events in it. Discord's own limits and its 429 answers are followed.
  - **When Discord fails or refuses:** unreachable means trying again later and later (up to 5 minutes). A deleted webhook (404) stops the sending until a restart.
  - **Too old:** events older than an hour are not sent.
- **Live** ([ADR 0055](../../docs/adr/0055-incident-events-on-events-live.md)): every stored event also goes to the topic `events.live`, with the incident as it is now, for the API's WebSocket and the dashboards. It is marked once the topic has confirmed it, so a crash sends it again rather than losing it.

An incident's ID is its first anomaly's, so reading the topic again gives the same incidents. A batch's changes are stored in one transaction before it is marked as read. After a crash, the open incident is loaded back and the batch read again, its anomalies dropped as repeats.

## Run it

- In Compose, with the detector: `task up PROFILES=shop,pipeline,ml,detector`. `correlator-migrate` creates its tables first.
- On this machine instead: `docker compose stop correlator`, then `task correlator:run` (needs `task up PROFILES=pipeline`).
- Break something: `task chaos -- db_outage` (profile `chaos`). With the detector's first anomaly, the log says `incident opened`; once it has judged 3 minutes past the last one, `incident resolved`.
- The incidents: `task correlator:incidents`, or the tables `incidents.incidents`, `incidents.incident_anomalies` and `incidents.incident_events` (`task pipeline:psql`).
- Discord alerts: make a webhook yourself (a channel's settings, then Integrations > Webhooks > New Webhook > Copy Webhook URL), put it in `.env` as `DISCORD_WEBHOOK_URL=...`, then `docker compose up -d correlator`. The URL is a secret: anyone who has it can post to the channel. Without it, the log says `discord notifications off`.
- Metrics: http://127.0.0.1:8140/metrics. An incident open now: `correlator_open_incidents`. How far behind real time it is: `time() - correlator_judged_until_timestamp_seconds`. Discord: `correlator_notifications_total{outcome}`, `correlator_discord_requests_total{result}`, and `correlator_notifier_stopped` (1 after a refused webhook). Live: `correlator_live_events_total`.

Settings are environment variables (`config.py`): `KAFKA_BROKERS`, `DATABASE_URL`, `ANOMALIES_TOPIC` (`anomalies`), `LIVE_TOPIC` (`events.live`), `RESOLVE_AFTER_S` (180), `START_FROM` (`latest` or `earliest`, for a group that has read nothing yet: `earliest` makes incidents of the week of anomalies the topic keeps), `DISCORD_WEBHOOK_URL`, `NOTIFY_EVERY_S` (5), `NOTIFY_MAX_AGE_S` (3600), `METRICS_PORT` (8140) and others.

## Code

| Module         | What it does                                                                            |
| -------------- | --------------------------------------------------------------------------------------- |
| `correlate.py` | The core: anomalies and progress markers in; incidents, their anomalies and events out  |
| `store.py`     | The `incidents` schema in platform-db: the open incident, repeats, the outbox, the lock |
| `discord.py`   | An event as a Discord message (within Discord's limits), and the webhook client         |
| `notify.py`    | The notifier: the outbox to Discord, with rate limits, back-off and expiry              |
| `live.py`      | The publisher: the live outbox to `events.live`, marked once the topic confirms         |
| `runner.py`    | The Kafka loop: read, drop repeats, correlate, store, mark as read; the chores          |
| `metrics.py`   | Prometheus metrics                                                                      |
| `cli.py`       | `correlator migrate` (that schema, Alembic, `migrations/`) and `correlator run`         |

## Tests

- `tests/test_correlate.py`: grouping, severity, resolution and a restart. A property test checks that anomalous minutes with fewer than 3 normal minutes between them are one incident.
- `tests/test_notify.py`: every way Discord can answer (429, a used-up limit, 5xx, unreachable, 404, 400), with a fake clock; and the webhook URL never reaching the logs.
- `tests/test_live.py`: the publisher with a fake producer: order, keys, the contract, and nothing marked that the topic did not confirm.
- `tests/test_service.py` runs the whole service against Redpanda and Postgres (Testcontainers) and requires the incidents the core makes of the same topic. A fake webhook (`FakeDiscord`, real HTTP on this machine) receives their events, and so does `events.live`.
- `task test` runs them with the rest. The tests with containers need Docker.
