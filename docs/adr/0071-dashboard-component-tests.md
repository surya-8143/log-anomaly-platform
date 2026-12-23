# 71. The dashboard's component tests: React Testing Library, MSW and jsdom

- **Status:** Accepted
- **Date:** 2026-12-23

## Context

Task 7.4 asks for tests with Vitest, React Testing Library and MSW, then a production image (that part has its own ADR).

The dashboard already had 162 tests, all of them in Node: they check what is worked out, such as a chart's geometry, the order of the live lines, a query's state (`stateOf`), and the keys that move along a list. Nothing checked what is drawn:

- which state a page shows;
- the words it uses for each error;
- where the focus goes;
- what the keyboard does;
- which requests a page sends.

Task 7.3 (b) checked those by hand in headless Edge ([ADR 0070](0070-dashboard-states-keyboard-phones.md)). That check found a real bug: `Answer` showed "Waiting" before "Refused", so a refused new span spun forever. A check by hand does not run again by itself, though, and CI never runs it.

The constraints:

- $0;
- the laptop's 16 GB;
- CI's Ubuntu runner, where `task test` already runs `npm test` in every workspace;
- each download approved first.

## Decision

Pages are tested as a reader uses them, in jsdom, with the API faked at the network by MSW, so the dashboard's own client runs.

**Two Vitest projects** (`vite.config.ts`). `npm test` runs both, and so does CI's `task test`.

- `unit`: `*.test.ts`, in Node, as before.
- `components`: `*.test.tsx`, in jsdom, with `src/test/setup.ts`.

**React Testing Library 16 and user-event 14.**

- Elements are found by role and name, as a screen reader names them: `getByRole("button", { name: "Try again" })`, never a class or a test ID. A test therefore fails when a name changes. The accessible name is the text in the DOM: "open" in the incidents filter is lowercase, and CSS capitalises it.
- user-event types, tabs and presses keys. jest-dom adds matchers such as `toHaveFocus` and `toHaveTextContent`.

**MSW 3** (`msw/http`, `msw/ws`, `msw/node`).

- It answers `fetch` and WebSocket, so the real `api` runs: openapi-fetch's URLs and query strings, `ApiError` from a problem, and the refresh after a 401. Each test sets its own handlers (`server.use`), and they are reset after it.
- **A request no handler answers fails its test.** The `onUnhandledFrame` callback records it, and `afterEach` fails the test on it. Otherwise a page could show "The API cannot be reached" for a request the test never planned, and still pass.

**jsdom 31,** not happy-dom. jsdom draws nothing and has no layout, so the setup fakes what React Router, the theme and the list ask of it:

- `ResizeObserver`: an element never changes size;
- `matchMedia`: the system theme is light;
- `scrollTo` and `scrollIntoView`: they do nothing.

The Live Logs test gives the virtualizer its sizes: `clientHeight` and `clientWidth` for the list, `offsetHeight` for a line.

**Helpers in `src/test/`:**

- `server.ts`: `server`, and `at(path)`, the path on the page's origin;
- `render.tsx`:
  - `appContext`: a client, a signed-in session and a fresh query cache;
  - `renderWith(ui)`: a component on its own;
  - `renderAt(path)`: the whole dashboard at a path, with its real routes in a memory router;
- `data.ts`: fixtures typed by the API's schema (`Schemas["Incident"]`), so the type check catches a fixture the API would never send. Times are counted from `T0` (09:30 IST), and the tests run in `Asia/Kolkata` (ADR 0064);
- `live.ts`: `liveFeed()`, the live feed's handshake (`auth`, `ready`, `subscribe`, `subscribed`) with `msw/ws`. A test then sends frames.

**Dates in CI's locale, wherever the tests run.** The page writes dates in the reader's own way (`Intl.DateTimeFormat(undefined, …)`), and Node takes that default from the system: en-IN on the laptop ("22 Dec 2026, 09:20"), en-US in CI ("Dec 22, 2026, 09:20"). The first CI run failed on two tests that expected the laptop's order. `src/test/locale.ts`, a setup file of both projects, makes the default en-US, as the time zone is pinned, so the laptop fails where CI would. A test that names a date also builds it with the page's own formatter (`moment(...)`): it checks which incident a link opens, not how dates are written.

**Two moves, so tests use the app's own parts:**

- the route array is now `routes.tsx` (`router.tsx` keeps `createBrowserRouter(routes)`);
- the query rule is `QUERY_DEFAULTS` in `api/queries.ts`.

Tests turn retries off unless a test asks for them (`retry: true`), because a retry waits a second.

**A file's first page waits for Vite** to compile its lazy route: about 2.5 s when every file compiles at once. `renderAt` waits for the frame for up to 15 s, and a component test may take 20 s. The wait ends as soon as the frame is there.

**What the 45 tests check:**

- the frame's title, skip link, focus and menu;
- `Answer`'s four states;
- sign-in;
- a page that fails;
- every route's tab title;
- the Overview, Incidents, an incident, Models, Live Logs and the Chaos Lab.

Sixteen bugs were planted, one at a time: each made a component test fail. The one first missed, a misnamed tab, led to `routes.test.tsx`.

## Consequences

- A change to what a page draws, says or asks is checked in CI with the rest, in about 15 s on the laptop.
- jsdom has no layout, so what depends on it is still checked in the browser (ADR 0070): the folded tables at 390 px, focus rings, sideways scroll, and how the charts look.
- A new page or state gets a test in `*.test.tsx` that finds things by role and name. A test that needs a class or a test ID usually means the element has no accessible name.
- A test answers every request its page sends, the ones that are not the page's point too: Incidents and Live Logs also ask `/api/health`, for their service filter's list, and the Overview for its tiles.
- `Answer`, `renderAt` and the fixtures are shared, so a change to one runs through many tests.
- 89 more packages in `devDependencies` (30.6 MB unpacked), none of them shipped to the page. MSW 3 is ESM only, which Vite and Vitest expect anyway.

## Alternatives considered

- **happy-dom:** smaller (71 packages, 26.6 MB) and usually quicker. React Testing Library's docs and examples use jsdom, and jsdom follows more of the DOM standard. Where the two differ, a test would check happy-dom's reading of it.
- **Vitest Browser Mode with Playwright:** a real browser, so layout too. But it downloads a browser of a few hundred MB, here and in CI, and runs slower. The layout checks stay in headless Edge (ADR 0070).
- **Mocking the `api` module (`vi.mock`):** quicker to write, but it skips the client. The refresh, `ApiError` and the URLs a page builds would go untested.
- **Testing each page's data functions only (as before):** they stay, but the bug ADR 0070 found was in the drawing, which no data function sees.
