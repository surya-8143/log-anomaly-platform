# 21. Node 24.16 or newer: Node 24.15 crashes at random on Windows

- **Status:** Accepted
- **Date:** 2026-12-15

## Context

On the Windows laptop, `services/shop-storefront/test/checkout.test.ts` failed about one run in 15. Vitest's worker process died in the middle of a test, with exit code 3221226505 (`0xC0000409`). No JavaScript error, no message on stderr, no entry in the Windows event log. CI (Linux) never failed. The laptop ran Node 24.15.0.

A process that dies without a word leaves only one way forward: take parts away until the crash stops. Each experiment below ran the same script many times as separate processes and counted the crashes.

| Experiment (Node 24.15.0 unless stated)                         | Crashed       | So                                               |
| --------------------------------------------------------------- | ------------- | ------------------------------------------------ |
| The checkout tests, with a marker line written before each step | ~1 in 15      | it dies at any step, even with no call to orders |
| The same work in plain Node, without Vitest                     | 10 of 150     | not Vitest                                       |
| … with shop-orders' `fetch` stubbed, and logging off            | 6 of 60       | not `fetch` (undici), not pino                   |
| … prom-client's default metrics off                             | in run 9      | not the event-loop and GC monitors               |
| A bare Fastify app, or a plain `http` server, with supertest    | 3 and 6 of 60 | not the storefront's code                        |
| A plain `http` server with Node's own `http` client             | 0 of 60       | the client matters                               |
| The supertest script on Node 20.20.2                            | 0 of 90       | Node 24 only                                     |
| Node 24 with V8's compilers off (`--jitless`)                   | 1 of 90       | not V8's JIT                                     |
| Node 24 with one GC thread (`--single-threaded-gc`)             | 13 of 90      | not the GC threads                               |

Left over: Node 24's native code (C/C++), triggered by ordinary HTTP traffic on loopback. That matches a known bug. libuv (Node's I/O library) called `RtlGetVersion()` on Windows with an `OSVERSIONINFOW` whose size field was never set ([libuv#5107](https://github.com/libuv/libuv/pull/5107)). With leftover data on the stack, Windows could write past the struct onto the stack's guard value (the `/GS` cookie). The process then kills itself on the spot with `0xC0000409` and prints nothing. Leftover stack data depends on what ran just before, so the crash looks random. That is most likely also why supertest's code path set it off and Node's own client did not. Node took the fix in 24.16.0 ([nodejs/node#62561](https://github.com/nodejs/node/pull/62561); a similar report: [nodejs/node#62991](https://github.com/nodejs/node/issues/62991)).

## Decision

Node **24.16.0 or newer** is required. The laptop and the storefront image use **24.24.0**, the newest 24.x LTS (a security release, December 2026).

- `engines` in the root and storefront `package.json` say `>=24.16.0`; npm warns on an older Node.
- `services/shop-storefront/Dockerfile` uses `node:24.24.0-alpine`. The image runs Linux, where this bug does not occur; it moves anyway, to stay on the laptop's version (ADR 0020) and to get the security fixes. The image grew from 274 to 293 MB; the shop's smoke test passed (200 of 200 checks).
- `.nvmrc` stays `24`: CI already installs the newest 24.x.

The same experiments on Node 24.24.0 (libuv 1.52.1):

| Experiment                               | 24.15.0   | 24.24.0  |
| ---------------------------------------- | --------- | -------- |
| supertest script                         | 5 of 90   | 0 of 90  |
| supertest script, `--single-threaded-gc` | 13 of 90  | 0 of 90  |
| the checkout tests' work in plain Node   | 10 of 150 | 0 of 150 |
| `checkout.test.ts` in Vitest             | ~1 in 15  | 0 of 100 |

## Consequences

- The checkout tests no longer crash, and nothing in the tests had to change: they were right, Node was wrong.
- The laptop has to move to Node 24.24.0 (`nvm install 24.24.0`, then `nvm use 24.24.0`). Until then npm warns about the engine, and the crash can come back.
- Any Node program on this laptop that opens TCP connections was exposed, not only the tests: `task shop:storefront` too. Moving Node fixes them all.
- A lesson for later flakes: a crash with no message is native code. Run the work outside the test runner, many times, and remove one part at a time; count crashes, not single runs.

## Alternatives considered

- **Replace supertest with Fastify's `app.inject()` (no sockets):** hides the trigger, not the bug. Node's TCP code would still crash at random, in the shop itself and in the next test that opens a socket.
- **Retry failed tests:** Vitest cannot retry a test whose worker process died, and a retry would hide a real defect.
- **Pin Node 24.14.1** (reported unaffected): older than the fix, and without the security fixes since.
- **Node 20:** no crashes, but it reached end of life in April 2026, and the storefront needs Node 24 (it runs TypeScript files directly).
