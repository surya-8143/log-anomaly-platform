# 62. The API under /api, so the dashboard can share its website

- **Status:** Accepted
- **Date:** 2026-12-23

## Context

Phase 7 builds the dashboard, a React app with pages of its own: Overview, Live Logs, Incidents, Templates, Models, Chaos Lab. React Router shows each page at a path in the address bar, such as `/incidents/4f2c…`, and a reload asks the server for that path.

The API's routes were at the root: `/auth/...`, `/health`, `/scores`, `/logs`, `/templates`, `/anomalies`, `/incidents`, `/models`, `/model-events`, `/chaos/...`, `/ws/live`, and `/docs`. Most of them are the names the dashboard's pages want.

The dashboard and the API are served from one website (origin), so the browser sends the refresh cookie and no CORS is needed:

- In production (task 7.4), nginx serves the built pages and forwards the API's requests.
- In development, Vite's dev server does the same.

Both have to tell from the path alone whether a request is for the API or for a page. With the API at the root, they would need a list of the API's paths, kept in step with the API by hand. Some paths could not be told apart at all: `/incidents` is both the API's list and the dashboard's page.

ADR 0058 planned CORS by allow-list for development instead, with the dashboard on `http://localhost:5173` calling the API on `http://127.0.0.1:8150`. That does not work with the refresh cookie. The cookie is `SameSite=Strict`, and `localhost` and `127.0.0.1` are different sites, so the browser never sends it.

On 2026-12-23 the user chose to put the API under `/api`.

## Decision

**Every route but the probes is under `/api`** (`config.PREFIX`):

| Path                              | What                                                |
| --------------------------------- | --------------------------------------------------- |
| `/api/auth/...`                   | sign-in; the refresh cookie's `Path` is `/api/auth` |
| `/api/health`, `/api/scores`, ... | the reads                                           |
| `/api/chaos/...`                  | chaos                                               |
| `/api/ws/live`                    | the live feed                                       |
| `/api/docs`, `/api/redoc`         | the API's documentation pages                       |
| `/api/openapi.json`               | the OpenAPI document                                |
| `/healthz`, `/readyz`             | the probes, left at the root                        |

- **The probes stay at the root.** Compose's health check, CI's smoke test and Kubernetes' probes (Phase 10) call them, never a browser, and they are the conventional paths.
- **Each router's own prefix starts with `PREFIX`**: `APIRouter(prefix=PREFIX)`, `APIRouter(prefix=f"{PREFIX}/chaos")`. `create_app` includes them without a prefix of its own. A request's matched route then knows its whole path, which the metrics label it with (ADR 0059). A prefix given to `include_router` would be left out of that label: `/incidents/{incident_id}`, not `/api/incidents/{incident_id}`.
- **The rate limits** count `/api/auth` per address, as they counted `/auth` (ADR 0058).
- **The dashboard's servers forward `/api` and nothing else.** Everything else is a page. Vite's proxy (task 7.1) and nginx (task 7.4) forward `/api`, the WebSocket included, unchanged, without rewriting the path.

## Consequences

- One rule tells the API from the dashboard, and it does not change when the API gets a route.
- The dashboard needs no CORS, in development or in production, and the refresh cookie works in both. `CORS_ORIGINS` (ADR 0058) stays for other origins, empty by default.
- `contracts/openapi.json` names the paths with `/api`, so the dashboard's generated client does too.
- Every caller changed: the tests, CI's smoke test, the READMEs and CLAUDE.md. The API is not public yet (Phase 11), so no one else calls it.
- A new router must start its prefix with `PREFIX`. Three tests check that:
  - `test_paths.py`: every documented route but the probes starts with `/api/`, the documentation pages are there and not at the root, and the probes stay at the root.
  - `test_permissions.py`: the permission matrix's table names each path with `/api`, and every route is timed under the path the document names.
- Eleven planted bugs were all caught: a router included with a prefix, the sign-in routes, the cookie set or dropped, or the limits' sign-in path back at `/auth`, a router or the live feed with no prefix, each documentation page back at the root, and `/healthz` under `/api`. The cookie dropped on the wrong path was missed at first: the tests checked only that logout's cookie had expired. A browser drops only the cookie of the same name and path, so the tests now check both (`test_auth.dropped`).

## Alternatives considered

- **The API at the root, and the dashboard's pages under a prefix of their own (`/app/...`).** The page paths in the address bar get longer, and nginx and Vite would still forward a list of paths. Kept as the fallback: React Router's `basename` would do it.
- **The API at the root, with Vite's proxy and nginx forwarding a list of its paths.** The list would have to follow every new route, and paths such as `/incidents` cannot be told apart from the pages.
- **The API on a host of its own (`api.example.com`), with CORS.** It needs a second name and certificate in Phase 11, CORS with credentials, and a cookie that is not `SameSite=Strict` across sites.
