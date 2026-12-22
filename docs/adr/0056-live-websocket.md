# 56. The live feed, /ws/live: one Kafka reader, a queue per dashboard

- **Status:** Accepted
- **Date:** 2026-12-22

## Context

Task 6.4 asks for the API's WebSocket, `/ws/live`. The dashboard (Phase 7) shows things as they happen:

- **Live Logs** shows each new line, filtered by service, severity or trace.
- **Overview** shows new anomalies and incidents.
- **Chaos Lab** times how long the detector takes to notice a fault. It needs both the anomalies and how far the detector has judged.

On 2026-12-22 the user chose "mixed sources" (ADR 0055):

- the correlator writes its incident events to `events.live`;
- the API reads `logs.parsed` and `anomalies` directly, and one Kafka reader per API process sends each dashboard what it asked for.

ADR 0055 was the correlator's half. This ADR is the API's half.

## Decision

**One reader per process** (`feed.py`, `KafkaFeed`). A thread reads the three topics with one confluent-kafka consumer:

- It assigns itself every partition by hand and never commits. Each API process sees everything, and two processes do not share the messages out between them, as a consumer group would.
- It starts at each partition's newest offset, read explicitly (the high watermark). Asking for "the end" (`OFFSET_END`) instead was resolved only at the first fetch, so a message sent just after the start could be missed. A test caught that race. History is for the REST routes; the socket is for what happens from now on.
- Without Redpanda, or before the topics exist, it logs that it is waiting and tries again every 10 s. The rest of the API works meanwhile, so Compose has no `depends_on` for it.
- It keeps about 4 MiB of fetched messages waiting at most (`queued.max.messages.kbytes`), in platform-api's 320 MiB.

**Each message is read by its contract** and made into a frame once, as text, `{"type", "data"}`. The text is sent unchanged to every dashboard that wants it:

| Topic         | Message                                   | Frame      |
| ------------- | ----------------------------------------- | ---------- |
| `logs.parsed` | a log line                                | `log`      |
| `logs.parsed` | the ingestor's progress marker            | none       |
| `anomalies`   | an anomaly                                | `anomaly`  |
| `anomalies`   | the detector's progress marker (ADR 0040) | `judged`   |
| `events.live` | an incident event (ADR 0055)              | `incident` |

A message that breaks its contract is skipped with a warning. A message with a Kafka `kind` header the API does not know yet (ADR 0055) is skipped quietly.

**The conversation.** Every message is a JSON object with a `type`.

1. **Sign in with the first message,** within 5 s (`LIVE_SIGN_IN_S`): `{"type": "auth", "token"}`, with the access token from `/auth/login` or `/auth/demo`. The answer is `ready`, with the user, the role and when the token expires.
   - The token is not in the URL. URLs end up in logs, proxies and the browser's history.
   - It is not in a header either. A browser cannot set `Authorization` on a WebSocket.
   - It is not a cookie. The refresh cookie is only sent to `/auth` (ADR 0049), and a cookie would open the socket to other sites' pages (cross-site WebSocket hijacking).
2. **Subscribe,** and again whenever the filters change (each replaces the last): `{"type": "subscribe", "channels": {...}}`.
   - `logs` takes `service`, `severity` and `trace_id`.
   - `anomalies` takes `service` and `kind` (window or trace). The `judged` frames go to every anomalies subscriber.
   - `incidents` takes no filter.
   - A channel left out is not sent. A filter left out lets everything through.
   - The answer is `subscribed`, with what was understood.
3. **Frames come as they happen.** A message that cannot be read gets an `error` frame, and the socket stays open.

**Its limits.**

- **The token's life.** The socket closes with 4401 when the access token expires, 15 minutes at most. A dashboard keeps it open by sending another `auth` before then, with a newer token of the same user from `/auth/refresh`. A token of another user closes it. Someone signed out or demoted is cut off within 15 minutes at most, as on the REST routes.
- **A dashboard that falls behind.** Each dashboard has its own queue of at most 1,000 frames (`LIVE_QUEUE`). The frames that would not fit are dropped, and the dashboard gets `{"type": "missed", "count"}` where they would have been. It can then catch up through the REST routes. A slow dashboard never holds up the feed or the others.
- **At most 100 dashboards** per process (`LIVE_MAX_CONNECTIONS`). The next one is closed with 1013 (try again later).
- **A message over 64 KiB** closes the socket with 1009 (uvicorn's `ws_max_size`). A dashboard's messages are a few hundred bytes.

Close codes: 4401 for not signed in, an expired token or another user's; 1013 for too many dashboards; 1009 for a message too big. The log names the user, never the token.

**The WebSocket library is wsproto** (downloaded with the user's OK). Uvicorn needs `websockets` or `wsproto` for WebSockets. wsproto is small, pure Python and sans-I/O, and h11, which it needs, was already there.

## Consequences

- A dashboard sees a line, an anomaly or an incident event about as soon as it is on its topic: the reader waits at most 100 ms for a fetch.
- Every API process reads every message of the three topics, wanted or not. The shop writes about 5 lines a second (ADR 0037), so that costs little.
- The frames are not stored. A dashboard that reconnects, or gets `missed`, fetches the gap through the REST routes. Incident events can repeat after a correlator crash (ADR 0055); the dashboard drops them by `event_id`.
- `test_feed.py` checks against a real Redpanda that the feed starts from the newest message, waits for a missing topic, and stops within 5 s without Kafka. It also checks how each kind of message is read.
- `test_live.py` checks the route with a fake feed: the filters, the frames, the sign-in, the token's expiry and renewal, the queue's `missed` notices and the limit on dashboards.
- `test_live_server.py` checks the real server over a socket: sign-in, a frame, and the 1009 close.
- Thirteen planted bugs were all caught. The first try missed one: progress markers from the ingestor sent to dashboards as lines. Only a warning showed it, so the test now checks that the feed says nothing.
- **Found by repeating the tests:** a test failed about once in eight runs, when Starlette's test client cancelled a dashboard's handler.
  - The handler's send and receive tasks were awaited with `asyncio.gather`. A gather cancelled while it waits raises a `CancelledError` of its own making. The server's cancel scope (anyio) does not take that one for its own, so the cancellation escaped it.
  - A cancellation while the handler waited also left both tasks running.
  - Now `_serve` waits with `asyncio.wait`, cancels both tasks however it ends, and reads how each ended.
  - Unit tests cover a cancellation 0 to 4 turns of the event loop after the dashboard leaves. With `gather`, those at 2 and 3 failed every time.

## Alternatives considered

- **Server-Sent Events.** One way only, so a filter change needs a new request, and `EventSource` cannot send a token except in the URL.
- **A consumer group per API process.** Kafka would keep offsets for readers that only want what is new, and a group with a random name per start leaves old groups behind.
- **A Kafka reader per dashboard.** A hundred dashboards would mean a hundred consumers, each with its own connections and buffers.
- **Blocking on a slow dashboard.** One dashboard on a bad network would delay every other one, and then the feed.
- **Closing a slow dashboard.** The dashboard would reconnect and fall behind again. A `missed` notice lets it decide what to fetch.
- **The token in the query string (`?token=`).** The simplest for a browser, but the token would end up in access logs.
