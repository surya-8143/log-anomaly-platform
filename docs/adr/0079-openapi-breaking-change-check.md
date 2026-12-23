# 79. The OpenAPI breaking-change check: deprecate before removing

- **Status:** Accepted
- **Date:** 2026-12-24

## Context

platform-api's OpenAPI document, `contracts/openapi.json`, is generated from its code and committed with it ([ADR 0060](0060-openapi-contract.md)). The dashboard's types are generated from it in the same pull request ([ADR 0063](0063-dashboard-scaffold.md)), so a change that breaks the dashboard fails its type check there. That does not protect every client:

- **A dashboard tab left open** still runs the build it loaded, against the new API. [ADR 0072](0072-dashboard-nginx-image.md) already handles such a tab's missing files; nothing handled its API calls.
- **Callers outside the dashboard,** such as the load test's routes (`loadtest/src/api-data.ts`) or someone's script, are not regenerated at all.
- **A reviewer cannot see a breaking change** in a 117 KB JSON diff.

The history shows it. #84 moved every route but the probes under `/api`. Run over the document's five versions, oasdiff reports 18 errors for that step alone ("API path removed without deprecation") and none for the others, which only added things. Nothing flagged it at the time.

The user chose oasdiff (v1.46.0, Apache-2.0) from its Docker image, so that the laptop and CI run the same thing. For breaking changes, they chose a policy: deprecate first and remove later, and in a rare exception, list the accepted change in a committed file that is reviewed.

## Decision

**`task api:breaking` compares `contracts/openapi.json` with the same file at a git revision** (`BASE`, default `origin/main`), with oasdiff's `breaking` check. CI runs it in the `lint` job of every pull request, against the pull request's base commit. The job's checkout has one commit only, so the step fetches the base first. `contracts/breaking.py` does the work.

**Every error fails it** (`--fail-on ERR`). Some examples:

- a route or path removed (`api-path-removed-without-deprecation`);
- a field of an answer removed, or made optional (`response-required-property-removed`, `response-property-became-optional`);
- a new required parameter or request field (`new-required-request-parameter`, `new-required-request-property`);
- a success status or media type removed.

Warnings are printed but do not fail. They are changes oasdiff cannot confirm from the document, such as a request parameter removed: FastAPI ignores a query parameter it does not know, so a client still sending one still gets its answer.

**Removing something takes two steps:**

1. **Deprecate it, with a sunset date at least 7 days ahead.**
   - A route: `deprecated=True, openapi_extra={"x-sunset": "YYYY-MM-DD"}`.
   - A field: `Field(deprecated=True, json_schema_extra={"x-sunset": "YYYY-MM-DD"})`.

   Deprecating without a date, or with one too soon, fails (`api-deprecated-sunset-missing`, `api-sunset-date-too-small`), as `--deprecation-days-stable 7` and `--deprecation-days-beta 7` ask.

2. **Remove it on or after that date.** oasdiff allows that (`api-path-removed-with-deprecation`). An earlier removal fails (`api-path-removed-before-sunset`).

The deprecation shows in the published document, and as `@deprecated` in the dashboard's generated types (openapi-typescript), so the dashboard's code stops using the route first. A week is long enough for an open tab to have been reloaded, and short for a one-person project. oasdiff's own example uses 180 days, a public API's kind of number.

**A change accepted as it is gets a line in `contracts/openapi-accepted.md`,** added by the pull request that makes the change, so that its review sees and accepts it. A line gives:

- the date;
- the method and the path;
- the change, in the report's words;
- why it was accepted.

oasdiff matches a line by the method, the path and the words, in any case, with other text around them. `breaking.py` gives it only the lines the pull request adds, compared with the base's copy of the file. An old line never excuses a later change, and the file keeps the record of every accepted break.

**oasdiff sees only what it compares:**

- **Its own folder.** `breaking.py` writes the base document, the new one and the accepted lines into a temporary folder under `.cache/`. It mounts only that folder, read-only. The container never sees the rest of the repo, `.env` among it.
- **No network.** It runs with `--network none`, no capabilities and `no-new-privileges`, and with `--allow-external-refs=false`, so a `$ref` in a document fetches nothing.
- **Not as root.** On Linux and macOS it runs as the user running the check (`--user`). The temporary folder is that user's alone, and root without capabilities could not read it: the first CI run failed that way ("permission denied"). Docker Desktop on Windows shares files with no owner to match.
- **A pinned image.** It is pinned by digest (`tufin/oasdiff:v1.46.0@sha256:00cd5ef3…`, linux/amd64): a tag can be moved to other code.
- **Never `--open`,** which uploads the comparison to oasdiff.com.

**Tests** (`contracts/tests/test_breaking.py`, marked `contract`) run the real image on small documents made for each rule, 14 in all:

- identical documents, and additions, pass;
- a removed route, a removed field and a new required parameter fail;
- a warning alone (an optional parameter removed) passes;
- deprecations with a sunset a month ahead pass, and those too soon or with no date fail;
- removal before the sunset fails, and removal after it passes;
- an accepted line passes only its own change;
- the API's own document reads, and fails with a route taken out;
- the same steps work with FastAPI's real output, for a route and for a field;
- the command, in a git repository of its own, gives oasdiff only the accepted lines the change adds.

The sunset dates are counted from the day the test runs. 8 planted bugs in `breaking.py` each made one fail. Among them: errors not failing, warnings failing, no least deprecation time, the base's accepted lines counted, and the accepted file ignored.

## Consequences

- **Removing a route or a field takes two pull requests, a week apart,** unless the first one accepts the break in `openapi-accepted.md`, where it is recorded.
- **Docker is needed** for `task api:breaking` and its tests, on the laptop and in CI. `task lint` stays without it. `task test:contract` now needs Docker too: 328 tests, about 50 s.
- **On the laptop, `origin/main` is only as new as the last `git fetch`.** CI compares with the pull request's exact base.
- **It checks shapes, not behaviour.** A route that keeps its shape but changes what a value means passes. The API's own tests cover behaviour.
- **Updating oasdiff** means changing the tag and the digest together in `breaking.py`. The tests then check every rule against the new version. The digest is the amd64 image's: an arm64 machine would need the image index's digest instead.

## Alternatives considered

- **oasdiff's release binary** (7.3 MB for Windows, 7.1 MB for Linux): one install per operating system, kept at the same version by hand. The image is the same everywhere, and Docker is already needed.
- **oasdiff's GitHub Action:** it runs in CI only, so the laptop could not run the same check before pushing.
- **openapi-diff (OpenAPITools):** it needs a JVM, and it has no sunset dates or stability levels to build a deprecation policy on.
- **Optic:** its CLI is open, but its workflow is built around its hosted service.
- **A version in the path (`/api/v2`)** for every breaking change: two APIs to keep for one client that ships with the API. Deprecation dates give clients the same warning for less.
- **Every breaking change in the reviewed file, no deprecation:** each one would need a reviewer's judgement, and the record would grow with every routine removal.
