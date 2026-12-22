# 63. The dashboard's scaffold: Vite and React, a client typed from openapi.json, the access token in memory

- **Status:** Accepted
- **Date:** 2026-12-23

## Context

Task 7.1 asks for the dashboard's scaffold: Vite, React, TypeScript, Tailwind, shadcn/ui, TanStack Query, React Router, and a typed client generated from `openapi.json`. Task 7.2 builds the pages on it.

What the scaffold has to work with:

- **The API** describes itself in `contracts/openapi.json`, written from its code and checked by `task lint` (ADR 0060). Every route but the probes is under `/api` (ADR 0062).
- **Signing in** (ADR 0049) gives a 15-minute access token, sent as `Authorization: Bearer`. It also sets a refresh cookie: httpOnly, `SameSite=Strict`, `Path=/api/auth`, replaced at each use. A refresh token used twice ends its whole sign-in, except for two tabs refreshing within a few seconds.
- **The page and the API share one website**: Vite's dev server forwards `/api` in development, and nginx will in production (task 7.4).

On 2026-12-23 the user approved the packages and chose the client generator: openapi-typescript and openapi-fetch.

## Decision

**The workspace** `dashboard/` (npm workspace):

- Vite 8 builds and serves it, with React 19.
- Tailwind v4, through its Vite plugin.
- shadcn/ui: the new-york style, the neutral theme as CSS variables, and the dark values ready for task 7.3.
- TanStack Query 5 for reading the API.
- React Router 8 (`createBrowserRouter`).
- `@/` means `src/`.

**The typed client.**

- openapi-typescript writes `src/api/schema.d.ts` from `contracts/openapi.json` (`npm run api:types`, `task dashboard:types`). The file is committed.
- `task api:openapi` writes both the document and the types. `task lint:contracts` fails if the types differ from the document (openapi-typescript's `--check`).
- openapi-fetch's `createClient<paths>` checks every call against those types: its path, parameters, body and answer. A path or a field the API does not have fails `npm run typecheck`.
- Nothing else is generated: no functions, no hooks. A page writes its query itself: `useQuery({ queryKey, queryFn: () => answer(api.GET("/api/health")) })`.

**Answers.**

- `answer(...)` gives an answer's data, or throws `ApiError` with its status and problem details (ADR 0057).
- Queries are not tried again after a refusal (4xx), and twice after a failure (5xx, or no answer).
- What one user read is cleared when the page signs out.

**The session** (`src/api/session.ts`):

- **The access token lives in the page's memory only**, never in localStorage. The browser keeps the refresh cookie, which the page never sees.
- openapi-fetch middleware puts the token on every request.
- When a route answers 401, the session refreshes once and sends the request again, from a copy made before it was first sent, so a body goes again too.
- Requests refused while a refresh is under way wait for that one refresh. Each refresh replaces the cookie the others would send.
- A request refused with a token already replaced is sent again with the new one, without another refresh.
- The sign-in routes are never refreshed for: `/api/auth/login`, `/demo`, `/refresh` and `/logout`. Their 401 means what it says, such as a wrong password.
- The page is signed out only when the refresh itself answers 401. A refresh that cannot be answered (429, 5xx, no network) forgets nothing, because the cookie may still be good.
- A reload forgets the token, so the page first asks for a refresh: the cookie says whether it is still signed in. The address stays as it was, so a link to a page opens that page once signed in.
- The refresh goes through a client of its own, which the middleware does not see.

**The dev server** forwards `/api`, the WebSocket included, to `http://127.0.0.1:8150` (`DASHBOARD_API` changes it), on `localhost:5173`. `vite preview` does the same on 4173.

**shadcn/ui's components** come from its registry (`npx shadcn@4.24.1 view button`) into `src/components/ui/`, as they are, except one line:

- The registry's components now import `cn` from shadcn's own `cn` package (0.5.2, 394 KB, MIT), a replacement for clsx and tailwind-merge.
- That package was not among the approved downloads, so `cn` comes from `src/lib/utils.ts`, built on clsx and tailwind-merge, which were approved.
- `shadcn init` was not run. It would also add `tw-animate-css` (not approved) and write its own `index.css`. The theme's variables are written by hand.

**TypeScript.** The dashboard is checked with the repo's TypeScript 6. `npm run typecheck` names it, because openapi-typescript 7.13 asks for TypeScript 5 (a peer dependency), so npm keeps a TypeScript 5.9 for it inside `dashboard/node_modules`. A bare `tsc` there would be that one.

**Tests.** Vitest, in Node:

- the session and the client against a fake API (11 tests): the token on each request, one refresh for requests refused together, the held answer, the body sent again, signed out only on a 401, never for a wrong password, the page-load refresh, and `answer`'s data or problem;
- that no page path is under `/api` (1 test).

Component tests come in task 7.4, with React Testing Library and MSW, which are downloads to ask for then.

## Consequences

- A change to the API shows up as a type error in the pages that use it, once `task api:openapi` has run. `task lint` fails until it has.
- A script injected into the page could use the access token while the tab is open. It can never read the refresh token, and nothing is left behind when the tab closes. A reload costs one refresh request.
- There is no refresh before the token expires. The first request after 15 minutes takes one round trip more.
- The live feed (task 7.2) signs in with `session.token()`, and the API closes it when that token expires (4401) unless a newer one comes. The Live page has to send the refreshed token.
- ESLint has no React rules yet (eslint-plugin-react-hooks, a download to ask for in 7.3 or 7.4).
- One bundle: 409 KB of JavaScript, 129 KB gzipped. The pages can be split once 7.2 makes it larger.
- What was downloaded, all on D: (`.cache/` and `node_modules/`):
  - about 108 MB in `node_modules`, close to the 110 MB measured before asking;
  - 24 MB in `dashboard/node_modules`: openapi-typescript and its TypeScript 5.9;
  - the shadcn CLI, 70 MB in npm's npx cache.
- vite went from 8.4.3 to 8.4.5 and rolldown from 1.4.0 to 1.5.1. The storefront's Vitest uses them too.
- Twelve planted bugs were all caught:
  - by the tests: no shared refresh; a wrong password refreshed for; signed out when the API cannot be reached; a second refresh; no copy of the request; no notice of a change; a 503 refresh taken as signed out; `answer` ignoring refusals; a page under `/api`;
  - by the type check: a field the API does not have, and a path it does not have;
  - by `--check`: stale types.
- Checked against the real API through Vite's proxy:
  - `/incidents` and `/healthz` get the page, and `/api/docs` the API's;
  - the demo sign-in sets the cookie on `/api/auth`, and the refresh with it answers 200;
  - `/api/health` answers 200 with the token and 401 without;
  - the WebSocket upgrades (101).

## Alternatives considered

- **@hey-api/openapi-ts**: it generates functions and TanStack Query hooks, more code to read and keep. **orval**: it generates hooks and MSW mocks, heavier still. The user chose openapi-typescript and openapi-fetch: types only, and the calls read as the API's paths.
- **The access token in localStorage.** It would survive a reload, but any script on the page could read it at any time (ADR 0049).
- **npm `overrides` to give openapi-typescript TypeScript 6.** Tried, both for its subtree and for the whole tree: npm does not apply overrides to peer dependencies, and kept TypeScript 5.9.
- **shadcn's `cn` package and `shadcn init`.** Both mean downloads that were not approved: `cn` and `tw-animate-css`. Either can be added once approved. Then `shadcn add` works as it is, and `src/lib/utils.ts` can go.
- **React Router's framework mode, or Next.js.** Server rendering is not needed: nginx serves the built files, and the data comes from the API.
