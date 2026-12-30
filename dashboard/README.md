# dashboard

The platform's dashboard: a React app that reads platform-api under `/api` ([ADR 0062](../docs/adr/0062-api-under-api-prefix.md), [ADR 0063](../docs/adr/0063-dashboard-scaffold.md)).

## Run it

```sh
task api:serve        # the API on http://127.0.0.1:8150 (needs `task up PROFILES=pipeline`)
task dashboard:dev    # the dashboard on http://localhost:5173
```

Vite's dev server forwards `/api`, the WebSocket too, to the API, so the page and the API share one website: the refresh cookie comes back, and no CORS is needed. Press **Try the demo**, or sign in as the admin.

The production build runs in Docker ([ADR 0072](../docs/adr/0072-dashboard-nginx-image.md)):

```sh
task up PROFILES=pipeline,api   # the API's container, and the dashboard on http://localhost:8160
```

`Dockerfile` builds `dist/` in Node and serves it with nginx as its own user; `nginx.conf` gives the page at each of its paths, forwards `/api` and the live feed to platform-api, and sets the Content-Security-Policy (only this website's scripts, styles and connections).

## How it is put together

| Path                  | What                                                                                                                                      |
| --------------------- | ----------------------------------------------------------------------------------------------------------------------------------------- |
| `src/api/schema.d.ts` | The API's types, written by openapi-typescript from `contracts/openapi.json`: never edit it                                               |
| `src/api/client.ts`   | `createApi()`: openapi-fetch checked against those types; `answer()` gives data or an `ApiError`                                          |
| `src/api/session.ts`  | Who is signed in; the access token in memory; one refresh on a 401                                                                        |
| `src/navigation.ts`   | The pages, in the sidebar's order (never under `/api`), and the tab's title                                                               |
| `src/theme.ts`        | Light, dark or the system's, kept in this browser; `public/theme.js` sets it before the first paint                                       |
| `src/routes.tsx`      | The address bar's paths; each page's code is fetched when it is first opened (`router.tsx` puts them in the browser's router)             |
| `src/pages/`          | The pages: Overview, Live Logs, a trace's lines, Incidents, Templates, Models and the Chaos Lab (task 7.2)                                |
| `src/charts/`         | Time charts and timelines drawn in SVG with d3's scales, each with its table (ADR 0064, 0066)                                             |
| `src/components/`     | What pages share: the frame (`Layout`), a query's states (`Answer`), a service's name, a status, a page's parts (`Part`, `Fact`, `Table`) |
| `src/live/`           | The live feed: `useLive` keeps a WebSocket to `/api/ws/live` open (ADR 0065)                                                              |
| `src/components/ui/`  | shadcn/ui components, from its registry                                                                                                   |
| `src/replay/`         | The website's recording: the API's answers, the live feed and the clock, played back (ADR 0111)                                           |

## The recording on the website

[The website](https://surya-8143.github.io/log-anomaly-platform/) is this dashboard on a recording of a real outage ([ADR 0111](../docs/adr/0111-a-recording-that-is-always-online.md)). `replay.html` loads `src/replay/`, which answers the pages from `replay/recording.json`; the dashboard itself knows nothing of it. `pages.yml` publishes it after each change on `main`.

```sh
task replay:build     # as the workflow builds it
task replay:preview   # look at it on http://localhost:4174/log-anomaly-platform/
```

To record another outage, with the whole platform running and no incident open:

```sh
task replay:record    # about 12 minutes; starts a real fault, which Discord hears of too
```

Leave the computer alone while it records: other work slows the shop down, and the detector sees that. The best moment is when the shop has between 100 and 300 lines a minute, since the file has to stay under 1 MB. Then run `npm test`, which checks the new recording, and look at it before you commit it.

## Change it

- The API changed: `task api:openapi` writes `contracts/openapi.json` and these types again; `npm run typecheck` then shows each page the change breaks.
- Add a shadcn/ui component: `npx shadcn@4.24.1 view <name>` prints its source. Copy it into `src/components/ui/`, with `cn` imported from `@/lib/utils` (ADR 0063).
- `npm test` (Vitest), `npm run typecheck`, `npm run build` (into `dist/`).

## Test it

`npm test` runs two Vitest projects ([ADR 0071](../docs/adr/0071-dashboard-component-tests.md)); `npx vitest run --project components` runs one.

- `unit`: `*.test.ts` in Node, for what is worked out: geometry, orders, states.
- `components`: `*.test.tsx` in jsdom, for what is drawn. React Testing Library finds elements by role and name, as a screen reader names them; user-event types and presses keys; MSW 3 answers the API's requests and the live feed at the network, so the real client runs. A request no handler answers fails its test.

Helpers in `src/test/`: `renderAt("/incidents")` opens the dashboard at a path, signed in; `renderWith(<SignIn />)` draws one component; `data.ts` has fixtures typed by the API's schema; `liveFeed()` fakes `/api/ws/live`. jsdom draws nothing, so layout (phone widths, focus rings) is still checked in a browser (ADR 0070).
