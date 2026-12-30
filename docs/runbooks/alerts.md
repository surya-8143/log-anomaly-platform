# When an alert about the platform goes off

What each of Prometheus' alerts means, where to look, and what helps. The rules are in [`alerts.yml`](../../observability/prometheus/alerts.yml), the reasons in [ADR 0093](../adr/0093-prometheus-and-grafana.md) and [ADR 0103](../adr/0103-drift.md).

These alerts are about the platform. When the _shop_ breaks, the platform opens an incident on the dashboard: that is its job, and none of these. **Nobody is sent a message yet:** they are on Prometheus' page "Alerts" and on Grafana's first dashboard.

## How to look

|                        | Docker Compose                                             | Kubernetes on the laptop                                                         |
| ---------------------- | ---------------------------------------------------------- | -------------------------------------------------------------------------------- |
| What is running        | `docker compose ps`                                        | `task k8s:kubectl -- get pods -A`                                                |
| A service's last lines | `docker compose logs --tail 50 detector`                   | `task k8s:kubectl -- -n platform logs deploy/detector --tail 50`                 |
| Lines before a crash   | the same, further up                                       | the same with `--previous`                                                       |
| Who has not read what  | `docker compose exec redpanda rpk group describe detector` | `task k8s:kubectl -- -n platform exec redpanda-0 -- rpk group describe detector` |
| Prometheus, Grafana    | http://127.0.0.1:8170, http://127.0.0.1:8180               | `task k8s:open`                                                                  |

On the server the same works after signing in with SSH, with `sudo k3s kubectl` ([guide](../oracle.md)).

**One rule for all of them:** starting a service again loses nothing. Each one goes on where it stopped, and lines wait in Redpanda for a day.

## A service

### ServiceDown

_A service has not answered Prometheus for 2 minutes._

1. Is it running? If it is not there, start it. If it starts again and again, see the next alert.
2. If it runs and does not answer, it hangs: keep its last lines, then start it again.
3. If several are down at once, look at what they share first: platform-db, then Redpanda.

### ServiceKeepsRestarting

_Three starts or more in half an hour._

1. Read the last lines before a start. A service ends itself when it cannot go on, and says why. Mostly the database or Redpanda is away: repair that, and it stays up by itself.
2. No such line? Then it was probably killed for its memory: `docker inspect` or `describe pod` says `OOMKilled`. Raise its limit only when you know what fills it.

## From a line to an incident

### NoLogLines

_log-ingestor runs, and no line has come for 3 minutes._ Even without customers there are some, from the health checks.

1. Does the shop write any? Look at the last lines of shop-storefront.
2. Is the Collector running, and what does it say? It keeps trying when Redpanda is away.
3. Do messages wait for `log-ingestor` in Redpanda? Then it is the one that hangs: start it again.

### DetectionLate

_The detector is more than 2 minutes behind. Usually it is 16 to 23 seconds._ An outage would be found that much later.

1. Look at who has not read what, for `log-ingestor` and for `detector`. The one with waiting messages is the slow one.
2. After a break this is normal, and gets better by itself: both read thousands of lines a second.
3. If it does not, look at the machine's processors and memory, and at platform-db.

### IncidentsLate

_The correlator is behind the detector._ Anomalies are found and do not become incidents. Read its last lines, then start it again.

### MessagesBroken

_A service skips messages it cannot read._ It goes on with the others.

1. The skipping service's lines name the field that is wrong.
2. The mistake is in the service that _wrote_ the message, usually in its newest version. Go back to the one before. The contract tests should have noticed: add the case to them.

### LogStorageFilling

_The log lines take more than 4 GB._ Keep fewer days (`LOG_RETENTION_DAYS` in `.env`, `RETENTION_DAYS` in log-ingestor's chart), or give platform-db a larger disk. Lines are deleted by whole days, once an hour.

## The models

### ModelRefused

_The detector refused the newest champion, and goes on with the version before._ The dashboard's page "Models" says why. Most often the version has other files or another length of minutes than the detector expects. Train again (`task ml:retrain`), or move the alias `champion` back in MLflow.

### RegistryUnreachable

_The detector cannot reach MLflow._ Detection goes on with the models it has, so there is no hurry. Look at MLflow and its database.

### NewKindsOfLines

_Five kinds of lines or more that did not exist yesterday._ Probably a new version of a service. The dashboard's page "Templates" shows them.

- **They are to stay:** let the shop run with them for some hours, then `task ml:retrain`, or "Retrain now" on the page "Models".
- **Each has a number or a name in it:** the parser takes something that changes for something fixed. It needs a new mask in [`libs/log-templates`](../../libs/log-templates/).

### LinesDrifted

_A service writes another mix of lines than in its model's training, for 3 hours._ There is a new version, or customers do other things. If it is to stay so, train again. Until then expect false alarms from this service.

### ScoresDrifted

_The model finds a service stranger than in its training, for hours._ Often its answers have become slower. Look at them first: this may be a real problem that grows slowly. If it is the new normal, train again.

## Telling people

### DiscordRefuses

_Discord no longer accepts the webhook, so nobody is told of incidents._ It was deleted, or its address is wrong. Make a new one in Discord, put it into `.env` yourself, and start the correlator again. The address is a secret.

### IncidentNotTold

_Discord was not told of an incident._ The message was refused, or was more than an hour old when Discord could be reached again. The incident is on the dashboard. Nothing is sent a second time.

### ApiFailing

_Many of the API's answers are errors, for 5 minutes._ The dashboard shows gaps. The API's lines name the request and the reason. Mostly it is platform-db.

### ApiSlow

_One in twenty answers takes longer than half a second, for 10 minutes._ Look at how many requests come in: one copy manages about 50 a second ([load tests](../results/performance.md)). On Kubernetes there are more copies when it is busy. If there are few requests, look at platform-db.
