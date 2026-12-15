# 18. Shop fault hooks: a silent admin API behind a token

- **Status:** Accepted
- **Date:** 2026-12-15

## Context

The platform's claim is that it notices when the shop goes wrong. To prove it, the chaos controller (task 5.1) must be able to make the shop go wrong on demand, and record when. Toxiproxy already slows or cuts the database (ADR 0015). Task 3.5 asks for faults inside the services themselves:

- **Four faults:** a share of requests that fail, extra latency, a memory leak, and a crash.
- **In each of the three services** (storefront, orders, payments), protected by a token.

The forces:

- **The detector must not be handed the answer.** If a fault announced itself in the logs (a "fault switched on" line, a `/admin/faults` request line), a model could learn that line instead of the symptoms. The evaluation would then measure nothing. The chaos controller keeps the ground truth (what was switched on, and when) on its own side.
- **An injected error must look like a real one.** It should leave the same traces as a bug: the same log lines, status code and metric.
- **The hooks are dangerous.** Anyone who can reach them can stop the shop. They must be off unless asked for, and must not leak the token.
- **Constraints:** $0, 16 GB RAM, a Windows laptop. A leak must not eat the laptop's memory.

## Decision

### The same admin API in every service

| Request                | What it does                                                                                       |
| ---------------------- | -------------------------------------------------------------------------------------------------- |
| `GET /admin/faults`    | The faults in force                                                                                |
| `PUT /admin/faults`    | Sets the faults: `{"error_rate", "latency_ms", "leak_mb_per_s", "duration_s"}`; replaces the state |
| `DELETE /admin/faults` | Switches everything off and frees the leaked memory                                                |
| `POST /admin/crash`    | Answers `202 {"status": "crashing"}`, then the process exits with code 1 after 100 ms              |

Every `/admin/faults` request answers the state: `{"error_rate", "latency_ms", "leak_mb_per_s", "leaked_mb", "expires_at"}`. `expires_at` is a UTC time such as `2026-12-15T10:01:00.000Z`, or `null`.

The `PUT` body is checked strictly. A field left out is off; a misspelt field or a number sent as text is a `400 invalid_request`. Fastify's own schema check would turn `"0.3"` into `0.3` and drop unknown fields, so the storefront checks the body by hand.

| Field           | Values                         | Effect                                                     |
| --------------- | ------------------------------ | ---------------------------------------------------------- |
| `error_rate`    | 0 to 1                         | The share of requests that fail with a 500                 |
| `latency_ms`    | whole, 0 to 60000              | Added before each request is handled                       |
| `leak_mb_per_s` | whole, 0 to 100                | Memory allocated every second and never used               |
| `duration_s`    | whole, 1 to 86400, or left out | Then everything switches off by itself (checked on access) |

### Off unless `FAULT_TOKEN` is set

- **`FAULT_TOKEN` empty or unset (the default):** the `/admin/...` routes do not exist. A request gets the normal `404 not_found` and is logged like any other.
- **`FAULT_TOKEN` set:** it must be 16 to 256 characters, or the service refuses to start. The error message gives the length, never the token.
- Requests must send `Authorization: Bearer <token>`. The two tokens are compared through their SHA-256 hashes, in constant time.
- **A refused request** gets `401 unauthorized` with `WWW-Authenticate: Bearer realm="shop-admin"`. It is logged as a warning, `"admin request refused"`, with `method`, `path` and `reason` (`no_token` or `wrong_token`). This is the only admin line ever logged; the token itself is never logged.
- The token is checked before the body is read.
- The user makes the token (`.env.example` shows how) and keeps it in `.env`, which is not committed.

### Silent: not logged, traced or counted

Admin requests that pass the token check leave no trace: no `request completed` line, no span, no `http_server_request_duration_seconds` sample. This is the same treatment as scrapes of `/metrics` (ADR 0017).

| Service    | How                                                                                                                                              |
| ---------- | ------------------------------------------------------------------------------------------------------------------------------------------------ |
| storefront | Admin routes are marked `config: { untracked: true }`; the trace hook and the fault hook skip them. Their own `onRequest` hook checks the token. |
| orders     | An ASGI middleware (`AdminHooks`) outside the request log middleware answers them. The FastAPI instrumentation leaves out `/admin/` paths.       |
| payments   | The admin mux is mounted on the root mux, beside `/metrics`, outside the logging and tracing middleware.                                         |

### Faults strike like bugs, on the shop's routes only

- **Where:** the shop's routes (products, cart, checkout, orders, payments). Not the probes (`/healthz`, `/readyz`), not `/metrics`, and not unknown routes. A fault must not make Compose or Kubernetes restart the container, and the metrics must keep coming.
- **Order:** first the latency (a sleep; in payments it ends early if the caller gives up), then the error with probability `error_rate`.
- **The error takes a bug's path.** It is raised as `injected error (fault hook)` (`InjectedError` in Python and TypeScript). The service's usual handler logs it as `"unexpected error"` with an `err` field and answers `500 {"error": "internal"}`. The `"request completed"` line, at level `error`, keeps the route.
- **The fault runs after routing,** so that the route is known:
  - storefront: an `onRequest` hook after the trace hook;
  - orders: a FastAPI dependency on its two routes;
  - payments: a `withFaults` wrapper around each handler.
- **The error message is the one tell.** A detector that reads the `err.message` text could spot it. The message is kept so that a person reading the logs is not misled. If it shows up as a shortcut in evaluation (Phase 5), the message can be made to look like a real failure.

### The leak

- Every second, a timer adds `leak_mb_per_s` buffers of 1 MB, each written in full so that it really takes memory (`process_resident_memory_bytes` rises).
- **The leak stops at 512 MB.** In a container, the memory limit (task 3.7) is reached first, and the out-of-memory kill is then the symptom.
- The memory is freed when the leak rate is set to 0, on `DELETE`, or when `duration_s` runs out.
- In tests, the timer is not run; the tests call the growth step themselves, with a smaller cap.

### The crash

The service answers `202`, waits 100 ms, then exits with code 1, without logging anything (`os.Exit`, `os._exit`, `process.exit`). A real crash does not say goodbye either. The symptom is the missing lines, then the restart lines when Compose or Kubernetes restarts the container.

Each service's `"... starting"` line says `fault_hooks: true` or `false`.

## Consequences

- **The chaos controller (task 5.1)** can switch faults on and off in any service over HTTP, and record the ground truth itself. `duration_s` lets a fault end even if the controller dies.
- **What the detector sees is only symptoms:** 500s and `"unexpected error"` lines, slower requests, growing memory, and missing lines after a crash.
- **The tests can check all of it without waiting:** clock, random draw, exit and leak cap can be replaced in each service, and in Go they run under `-race`.
- **We must look after:**
  - the token: it is never in a log line or error message, and never committed;
  - the cap, if containers get more memory;
  - the one tell in `err.message`;
  - the fact that the admin routes share the shop's port. In Kubernetes (Phase 11), a NetworkPolicy should allow only the chaos controller to reach them.

## Alternatives considered

- **A separate admin port:** cleaner isolation, but a fourth port per service to publish, document and protect, for a demo on one laptop. The token, the default-off rule, and a NetworkPolicy later are enough.
- **Logging admin requests like any other:** simpler, but a model could learn "/admin/faults was called" instead of the symptoms. The evaluation would then measure nothing.
- **Faults through an environment variable and a restart:** no API to protect, but a restart is itself a symptom, and faults could not be switched on and off during a run.
- **Toxiproxy for everything:** it already covers the database link and can slow or cut HTTP between services. It cannot leak memory, crash a process, or make a service fail the way its own bug would.
- **An error with its own message per service, or a fake "real" message (`connection reset`):** a fake message would mislead a person reading the logs. One honest message is kept for now and watched as a possible shortcut.
