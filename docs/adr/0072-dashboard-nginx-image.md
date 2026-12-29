# 72. The dashboard's production image: nginx, as its own user, on the API's website

- **Status:** Accepted. [ADR 0089](0089-the-platforms-charts.md): the API's address comes from `API_URL`, and the DNS server from the container's own settings, no longer from `nginx.conf`. [ADR 0098](0098-the-way-in-from-the-internet.md): behind a cluster's entrance, nginx believes it about who a visitor is.
- **Date:** 2026-12-23

## Context

Task 7.4's second part: the dashboard's production build, served from an nginx image.

Until now the dashboard ran only under Vite's dev server (`task dashboard:dev`). Vite builds `dist/`, a page and its files:

- `index.html` and `theme.js` keep their names;
- the code and styles under `assets/` carry a hash of their content in their names.

What the server has to do:

- **Give the page at each of its own paths.** `/incidents/<ID>` loaded afresh is the dashboard's path, not a file. The page's router draws it.
- **Share one website with the API** (ADR 0062). Under Vite, `/api` and the live feed's WebSocket are forwarded to platform-api. So:
  - the refresh cookie (`SameSite=Strict`, `Path=/api/auth`) comes back;
  - no CORS is needed;
  - the page asks `/api/...` on its own origin.
- **Fail a missing file.** After an update, an old tab asks for a page's code by its old hashed name. That request must fail, so that `PageError` says the code is gone and offers Reload (ADR 0069). A server that answers every unknown path with the page breaks this: the import gets HTML.
- **Allow only the website's own scripts.** ADR 0069 made the theme's early script a file (`public/theme.js`) for this.
- **Keep the sign-in limit per browser.** platform-api counts sign-ins per client address (ADR 0058). Behind a proxy, every browser would arrive from the proxy's one address and share one limit. ADR 0058 said to set `FORWARDED_ALLOW_IPS` behind a proxy.

The constraints: $0; RAM (the default stack stays under about 6 GB); images built from the repo root (ADR 0020); each download approved first. The approved images were `node:24.24.0-alpine` (the storefront's build image) and `nginx:1.30.9-alpine`, the official stable line.

## Decision

`dashboard/Dockerfile` builds in Node and serves with nginx as its ordinary user. `dashboard/nginx.conf` is the whole configuration. A Compose service `dashboard` in the `api` profile publishes it on http://localhost:8160.

**The build** (stage `node:24.24.0-alpine`):

- `npm ci --workspace dashboard --include-workspace-root --ignore-scripts`. It needs only:
  - the root's `package.json` and lockfile;
  - `contracts/package.json` and `contracts/ts/`, the message types the live feed imports;
  - `dashboard/`.
- Then `npm run build`, as `task dashboard:build` runs it: the type check, then Vite.
- `.dockerignore` lets those in, and still keeps out `node_modules` and `dist`. The build context is about 0.8 MB.

**The image** (`nginx:1.30.9-alpine`, 102 MB):

- the base's own site and pages are removed; `nginx.conf` replaces the main configuration;
- it runs as `USER nginx` (101), so the configuration has:
  - no `user` line;
  - `listen 8080`;
  - the pid file and every temporary path under `/tmp`.
- The base's entrypoint scripts find nothing to change and step aside.

**The Compose service** runs it hardened:

- `read_only: true`, with a tmpfs on `/tmp`;
- `cap_drop: [ALL]` and `no-new-privileges`;
- 64 MB;
- a health check on `/healthz`, answered by nginx itself;
- no `depends_on`: it starts without the API.

**What nginx serves:**

- `/assets/...`: the file, or a 404, never the page. Cached for a year (`public, max-age=31536000, immutable`): a hashed name never changes.
- `/api/...`: forwarded to `http://platform-api:8150`.
  - HTTP/1.1 with the WebSocket's `Upgrade`. uvicorn pings the feed every 20 s, inside nginx's 60 s.
  - The address is a variable, looked up through Docker's DNS (`resolver 127.0.0.11`) at each request. So nginx starts without the API, and finds it again after a restart.
  - `X-Forwarded-For` is set to the connecting address, never appended to, so a browser cannot claim another.
  - When the API does not answer, nginx answers a problem (`application/problem+json`, 502 "The API cannot be reached." or 504), as the dashboard reads every error (ADR 0057). The API's own 502s pass as it sent them.
- Anything else: the file if there is one (`theme.js`), otherwise `index.html`. Both are `no-cache`, so a new version shows at the next load.
- Every answer carries:
  - `Content-Security-Policy: default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self'; font-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'`. `connect-src 'self'` covers the live feed's `ws://` on the same host;
  - `X-Content-Type-Options: nosniff`;
  - `Referrer-Policy: same-origin`;
  - `Cross-Origin-Opener-Policy: same-origin`;
  - a `Permissions-Policy` turning off the camera, microphone and location.
- The access log is a JSON line per request, like the other services' logs. It logs the path without its query, so search words stay out. nginx's own error lines still quote the request.

**platform-api** gets `FORWARDED_ALLOW_IPS: "*"` in Compose, so uvicorn takes the client's address from `X-Forwarded-For`. Any sender is trusted, which is safe here for two reasons:

- the API's port is published on 127.0.0.1 only, so only nginx and this machine reach it;
- nginx overwrites the header.

The other choice was trusting the Compose network's range. That range is Docker's to pick, and it includes the gateway through which this machine's own requests arrive anyway.

**Checked:**

- On the laptop, the image ran with Compose's limits (read-only, `/tmp` only, no capabilities), in front of the API run by `task api:serve`. A test copy of `nginx.conf` named `host.docker.internal:8150` instead of `platform-api:8150`.
  - With curl: the page at `/` and `/incidents`; a missing chunk a 404; each file's cache header; the security headers on every answer; the demo sign-in and its cookie through nginx; with the API stopped, the 502 problem.
  - In headless Edge (with `--disable-extensions`): signing in; every page; the live feed's socket at `ws://localhost:8160/api/ws/live`, answered `ready` then `subscribed`; a reload at `/incidents`, still signed in by the cookie. No CSP refusal, no script error.
- CI's images job builds the image beside platform-api's, and checks the real Compose wiring: health, the page at a deep path, a 404 for a missing file, the CSP header, and a demo sign-in through nginx.

## Consequences

- `task up PROFILES=pipeline,api` serves the production dashboard on http://localhost:8160, next to the API on 8150. `task dashboard:dev` stays for working on it.
- A new script, style or connection elsewhere breaks under the CSP, on purpose. For example:
  - an inline `<script>`, or a library that injects a `<style>` (a Radix dialog's scroll lock does);
  - a font from a CDN;
  - the API on another origin.

  Change `nginx.conf` and this ADR together. Open the built image in a browser and look for CSP refusals in the console.

- The dashboard's version is the image's. An old tab finds its page's code gone after an update and offers Reload (ADR 0069).
- The live run of Phase 7's "done when" can use this image, or Vite; both forward the same way.
- The image does not rebuild the dashboard's API types: `schema.d.ts` is committed, and `task lint` checks it.
- nginx's error lines quote the request line, query included, when the API does not answer. Search words can reach those lines, never a token: the live feed signs in by a message, not the URL.

## Alternatives considered

- **`nginxinc/nginx-unprivileged`:** made to run as non-root on 8080, but it is another image to trust and to approve. The official one does the same with five lines of configuration.
- **Vite's `preview` or a Node static server in the storefront's image:** a Node process for static files. It is heavier (about 250 MB against 102 MB) and would need its own proxy for `/api` and the WebSocket.
- **Caddy or Traefik:** fine servers, but the plan names nginx, and nginx is the one most readers know.
- **The page on its own port, calling the API by CORS:** the refresh cookie is `SameSite=Strict` on `/api/auth`, and ADR 0062 chose one website. It would also need `connect-src` for another origin.
- **Answering unknown `/assets/` paths with the page (a plain `try_files $uri /index.html`):** the usual SPA rule. Here it turns a missing chunk into a module of HTML, and the reader gets an error the page cannot explain.
- **Trusting only the Compose network's range for `X-Forwarded-For`:** see above. It would need a fixed subnet, which could collide with other projects' networks on this machine.
