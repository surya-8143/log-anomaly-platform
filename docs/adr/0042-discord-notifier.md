# 42. Discord alerts: an outbox of incident events, sent by the correlator

- **Status:** Accepted
- **Date:** 2026-12-21

## Context

The correlator stores each incident's events (opened, escalated, resolved; ADR 0041), but tells no one. The plan wants a Discord alert on open and on resolve, rate-limited, through a webhook that **the user** creates and keeps as a secret.

A Discord webhook is a URL for one channel. Its token is part of the URL, so posting to it needs no bot and no login, and **whoever has the URL can post to the channel**. Discord's rules, checked on 2026-12-21 at docs.discord.com:

- `POST /webhooks/{id}/{token}`. With `?wait=true`, Discord answers once the message is saved; without it, a message that is not saved gives no error.
- **Size limits:**
  - content up to 2,000 characters; up to 10 embeds in a message;
  - an embed's title up to 256 characters, up to 25 fields, a field's value up to 1,024;
  - all embeds of a message together up to 6,000 characters.
- **Rate limits** come in response headers (`X-RateLimit-Remaining`, `X-RateLimit-Reset-After`) and must not be hard-coded. A 429 carries `retry_after` in its body and a `Retry-After` header.
- **Refusals:** a webhook that answers 404 must not be used again. More than 10,000 refused requests (401, 403, 429) in 10 minutes get the IP banned for a while.
- **Mentions:** webhooks parse mentions by default, so text like `@everyone` in a message would ping the whole server.

Constraints: $0 (webhooks are free), Claude never handles the URL, and a Discord outage or a crash must not lose an alert.

## Decision

**The correlator sends the events itself, from an outbox in its own tables, as a chore of its loop. It sends at most one message every 5 s, with up to 10 events in it, and follows Discord's rate limits.**

**The outbox**

- `incidents.incident_events` gets `notified_at` and `notification` (migration 0002): `sent`, `expired` or `rejected`. Null means not handled yet.
- An event is stored with the batch that made it (ADR 0041) and marked only once Discord has confirmed the message (`wait=true`). Delivery is at least once.
- At start, events a previous run left unsent are looked for first.

**One call of the notifier** (`notify.py`) runs after every poll of the loop, sends at most one message, and never sleeps. When it may not send yet, it returns, and a later call sends.

- **Order:** the oldest unsent events first, as many as fit in one message: up to 10 embeds and 6,000 characters.
- **Its own limit:** at most one message per `NOTIFY_EVERY_S` (5 s). That is 12 a minute at most, under Discord's 30 a minute per channel. A burst of events goes out as a few messages, not a flood.
- **Discord's limits:** after a message that used up the webhook's allowance (`X-RateLimit-Remaining: 0`), it waits for `X-RateLimit-Reset-After`. After a 429, it waits for `retry_after` from the body, else `Retry-After`, else 5 s.
- **Discord unreachable, or a 5xx:** the same message again after 2 s, 4 s, 8 s… up to 5 minutes.
- **401, 403 or 404 (the webhook was deleted, or the URL is wrong):** the notifier stops until the correlator restarts, and the events stay in the outbox for a fixed URL. Correlation goes on.
- **Another 4xx (a message Discord refuses):** its events are marked `rejected` and the next ones go on. A retry would not mend it; it is a bug to fix.
- **Events older than `NOTIFY_MAX_AGE_S` (an hour)** are marked `expired`, not sent. After a long outage, or once a webhook is set, no one wants an hour-old "opened".

**The message** (`discord.py`): one embed per event.

- **Title and colour:** "Incident opened: critical", "Incident escalated: major" or "Incident resolved". The colour shows the severity (yellow, orange, red), and green when resolved.
- **Fields:** services, start, how long it was unusual (when resolved), counts, silent services, services with error lines, the top 3 log lines never seen in training, and up to 3 trace IDs.
- **Footer:** the incident ID.
- **Times** are Discord timestamps (`<t:…:T>`), which each reader sees in their own time zone.
- **A text line** sums the message up for phone notifications.
- **`allowed_mentions` is empty:** log text in a message cannot ping anyone.
- **The incident is shown as it is when the message is sent.**

**All three events are sent,** escalations too. A minor incident turning critical is exactly when someone should look.

**The secret**

- `DISCORD_WEBHOOK_URL` lives in `.env`, which is gitignored. The user creates the webhook and pastes it there; `.env.example` explains how.
- It is a pydantic `SecretStr`. Settings refuse anything but `https://` on Discord's hosts with a path `/api/webhooks/<id>/<token>`. Plain `http://127.0.0.1` is also taken, for test fakes. The error message never quotes the value.
- The logs never hold it:
  - httpx and httpcore, whose own lines name the URL, are turned down to warnings;
  - request errors are logged by their type only (`ConnectError`), never by their text;
  - a test runs through every path with the log level at debug and finds neither the token nor `/api/webhooks` in the output.
- **Unset or empty:** no notifier, and incidents are only logged, as before.

## Consequences

- **No alert is lost** to a Discord outage or a crash. One can come twice: Discord's webhooks take no idempotency key, so a crash between Discord's answer and the mark sends that message again.
- **The loop waits for Discord during one request at most** (`NOTIFY_TIMEOUT_S`, 10 s). During an outage that happens once per back-off step, so once every few minutes at worst.
- **A late message shows the incident as it is at that moment.** An "opened" sent after an outage can already list services that joined later.
- **A refused webhook needs a restart once `.env` is fixed:** `docker compose up -d correlator` reads `.env` again.
- **Setting a webhook later sends the last hour only.**
- **The tests:**
  - **Messages:** fields, limits, no mentions, the request with `wait=true`.
  - **Notifier:** a fake clock and httpx's MockTransport cover order, batching, the 5 s gap, 429s, used-up limits, back-off and its cap, refusals, rejections, expiry, and the secret.
  - **Mutation check:** logging an error's text, a fixed back-off, not stopping on 404, ignoring `retry_after`, ignoring a used-up limit, never expiring, and querying while idle each fail a test.
  - **Store and migration:** the outbox; events stored before 0002 wait in it.
  - **End to end:** with Redpanda, Postgres and a fake webhook over HTTP: opened, escalated and resolved arrive. Events left by a run without a webhook are sent after a restart. A refused webhook stops the notifier but not the correlator.

## Alternatives considered

- **A separate notifier service:** one more container and process for a few messages an hour. It would read the correlator's tables, which ADR 0030 keeps to their owner, or need a topic of its own.
- **Send when the event happens, with no outbox:** an outage or a crash at the wrong moment loses the alert.
- **A thread in the correlator:** the loop would never wait for Discord. But the two would share the process, and an error in the thread would need a way to stop it. The chore runs in one thread, and a fake clock tests every timing.
- **A Discord bot:** it needs a bot token, the gateway connection and permissions. A webhook does all this task needs.
- **Only opened and resolved, the plan's words:** escalations are worth the extra message (see the decision).
- **An alert per anomaly:** that is the noise incidents exist to remove.
