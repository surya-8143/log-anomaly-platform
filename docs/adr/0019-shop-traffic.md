# 19. Shop traffic: k6 shoppers on a day's curve, one trace per request

- **Status:** Accepted
- **Date:** 2026-12-15

## Context

The detector learns what "normal" looks like from the shop's own logs (task 5.2: a 12 to 24 hour baseline), then must notice faults (task 5.6: a chaos campaign). Without visitors, the shop writes almost nothing. Task 3.6 asks for a traffic generator: a k6 container that runs realistic user journeys, with traffic that varies over time.

The forces:

- **The window model** (Isolation Forest over 30 s windows per service) reads log volume, error ratio and template counts. If traffic were flat, a busy evening would look like an anomaly. Normal traffic must rise and fall, and the baseline must cover the whole range.
- **The sequence model** reads the template sequence of one request (`trace_id`) across the services (PLAN, "Detection design"). ADR 0017 left open whether k6 should tie a whole journey into one trace.
- **Normal traffic has normal errors:** a card is declined now and then, and people ask for pages that do not exist. A detector trained without them would flag every 404.
- **Constraints:** $0, 16 GB RAM, a Windows laptop. k6 2.4 is already installed (task 0.1).

## Decision

### k6, in TypeScript, in `loadtest/`

- The scripts are TypeScript, which k6 2.4 runs directly, in the npm workspace `loadtest/`. `@types/k6` lets `task lint` type-check them.
- The pure parts are in their own files with no k6 imports, so Vitest tests them: the traffic curve (`profile.ts`), the settings (`settings.ts`) and the random choices (`choices.ts`).
- The journeys (`journeys.ts`) need k6 and a running shop. `task shop:traffic-smoke` (`smoke.ts`) runs each journey 10 times without pauses. It fails unless every check passes and no request fails.

### Journeys

Each visitor follows one journey, pausing 1 to 5 s after each request:

| Journey        | Share | Steps                                                                                            |
| -------------- | ----- | ------------------------------------------------------------------------------------------------ |
| `browse`       | 50 %  | Product list, then 1 to 4 products                                                               |
| `abandon_cart` | 25 %  | Product list, 1 or 2 products, a cart with 1 to 3 products; sometimes removes one or looks at it |
| `buy`          | 20 %  | The same cart, then looks at it and checks out; on a 502 or 504, waits and tries once more       |
| `mistakes`     | 5 %   | 1 or 2 of: an unknown product, an unknown cart, checkout of an unknown cart, quantity 0 or 11    |

- **Checks** say what a working shop answers to each step, for example checkout answers 201 or 402. The k6 summary then shows which steps went wrong.
- **A 4xx is not a failure.** The response callback counts only 5xx and network errors in `http_req_failed`, because the mistakes are made on purpose.
- **Requests time out after 10 s,** as an impatient visitor would give up.

### One request, one trace

k6 sends no `traceparent`, so each request starts its own trace in the storefront. A checkout's trace carries on to orders and payments (ADR 0017). This matches the plan's sequence model, which reads one request.

A trace per journey would last minutes, because of the pauses. The detector's per-trace buffer would then wait that long before it could score anything.

### Traffic on a day's curve, as an open model

- **An open model.** k6's `ramping-arrival-rate` executor starts new journeys at a planned rate, whether or not the shop keeps up. When the shop is slow, visitors pile up as they would on a real site, and the slowness shows. A fixed number of looping visitors would instead slow down with the shop and hide the problem.
- **The rate follows a day** (`HOURLY_SHAPE`): quiet at night (5 % of the peak at 3 to 4 a.m.), a lunchtime bump (75 %) and the evening peak (100 % at 8 p.m.). Each simulated hour is one stage, ramping linearly to the next hour's level. Each hour wobbles by up to ±15 %, from a seeded random number generator, so no two days are the same but a run can be repeated. The rate never drops below 1 journey a minute.
- **A day is squeezed into 60 real minutes by default.** A 12-hour baseline then covers 12 days of ups and downs, and every traffic level appears many times. `TRAFFIC_DAY_MINUTES=1440` gives real time.
- **At most 100 visitors at once** (`TRAFFIC_MAX_VUS`). Past that, k6 drops new journeys and counts them in `dropped_iterations`, like visitors who give up on a shop that is too slow. This also caps k6's memory.

Defaults, each a `TRAFFIC_*` environment variable (`loadtest/src/settings.ts`):

| Setting                   | Default                 | Meaning                                         |
| ------------------------- | ----------------------- | ----------------------------------------------- |
| `TRAFFIC_BASE_URL`        | `http://127.0.0.1:8100` | The storefront                                  |
| `TRAFFIC_DAY_MINUTES`     | 60                      | Real minutes per simulated day                  |
| `TRAFFIC_RUN_MINUTES`     | 1440                    | Length of a run                                 |
| `TRAFFIC_PEAK_PER_MINUTE` | 60                      | Journeys started per minute in the busiest hour |
| `TRAFFIC_START_HOUR`      | 8                       | Simulated hour at the start                     |
| `TRAFFIC_WOBBLE`          | 0.15                    | How far each hour may stray from the curve      |
| `TRAFFIC_SEED`            | 1                       | Seeds the wobble                                |
| `TRAFFIC_THINK_SCALE`     | 1                       | Multiplies the pauses (0: none)                 |
| `TRAFFIC_MAX_VUS`         | 100                     | Visitors at once, at most                       |

At the defaults, the curve averages 47 % of the peak, about 28 journeys a minute. A journey makes about 5 storefront requests (measured: 1133 requests for 225 journeys), so that is about 140 storefront requests a minute.

The names start with `TRAFFIC_` because a local k6 run sees the whole system environment, where a plain `BASE_URL` or `SEED` could belong to something else.

### Metrics that stay small

- Each request is tagged with its route, such as `name: POST /cart/:cartId/items`, and with its journey.
- The `url` tag is dropped (`systemTags`). Every cart has its own URLs, and a time series per cart would grow k6's memory through a 24-hour run.

### Where it runs

- **`task shop:traffic`** runs the local k6 binary against `127.0.0.1:8100`. Extra k6 flags follow `--`, for example `task shop:traffic -- -e TRAFFIC_RUN_MINUTES=10`.
- **The container** is `shop-traffic`: the image `grafana/k6:2.4.0` (the same version as the binary), the Compose profile `traffic`, 256 MB of memory, and a restart when a run ends.
  - Until task 3.7 puts the shop in Compose, it reaches the storefront on this machine through `host.docker.internal`. Docker Desktop forwards that name to the host's loopback, which was tested.
  - Task 3.7 points it at the storefront container instead, and moves it into the `shop` profile, so that `task up` starts the traffic too.
- **No usage statistics:** k6 sends anonymous usage reports by default. `K6_NO_USAGE_REPORT=true` turns them off in both the task and the container.

## Consequences

- **Tasks 5.2 and 5.6 can run** a baseline of any length, and a chaos campaign, under traffic that varies like a real shop's. Faults then land at quiet and busy times alike.
- **A short check of the whole shop** exists: `task shop:traffic-smoke`.
- **The traffic is what the detector learns as normal.** Changing the journey mix or the curve later changes the baseline, so the models must be retrained afterwards.
- **k6's own output is not a shop log.** The log pipeline (Phase 4) must not collect the `shop-traffic` container's output as one of the shop's services.
- **Under a fault, many visitors can be waiting at once,** up to the 100-visitor cap. `dropped_iterations` in the k6 summary shows when the cap was reached.

## Alternatives considered

- **Locust (Python):** good, but another tool to download, and heavier per visitor. The plan names k6, and it is already installed.
- **A hand-written generator in Python or Go:** it would have to rebuild arrival-rate control, per-route metrics and checks, which k6 already has.
- **A closed model** (a fixed number of looping visitors): simpler, but it slows down with the shop and hides slowness (coordinated omission).
- **One trace per journey:** it ties a visit together, but conflicts with the plan's per-request sequence model, and would keep traces open for minutes.
- **A real-time day by default:** realistic, but a 12-hour baseline would see each traffic level only once. It remains available with `TRAFFIC_DAY_MINUTES=1440`.
- **k6's browser module (real Chromium):** realistic page loads, but much more memory per visitor, and the shop has no web pages yet.
