# 46. The detector's model events: which version judged, and from when

- **Status:** Accepted. Since [ADR 0106](0106-shadow-mode-and-promotion.md) the table also tells how each new version fared (`passed`, `rejected`, `shadow`, `promoted`, `dropped`), and `logad` writes its decisions there too.
- **Date:** 2026-12-22

## Context

Task 6.1 lists a `model_events` table. The dashboard's Models page (task 7.2) shows versions, champion and challenger, and an incident's page should say which model judged it.

MLflow's alias `champion` says which versions **should** run. What actually ran can differ (ADR 0038):

- **Swaps lag.** The detector asks every 30 s and swaps between batches.
- **Refusals.** A version whose files fail their checks is refused, and the previous one keeps running. MLflow does not know.
- **Cache fallbacks.** At start, with MLflow down or its version refused, the detector runs the version it loaded last, from its cache.
- **Folders.** With `MODELS_FROM=folders` (tests, the end-to-end stack) there is no version at all.

Each window score and anomaly already carries its `model_version`. Nothing records when a version started judging, which one it replaced, or why a newer one never ran. The detector's own log lines say so, but they are not collected, by design (ADR 0035).

MLflow keeps no history of an alias either: moving it overwrites it.

On 2026-12-22 the user chose that the detector writes these events itself, in its own schema, and that the platform API reads them (task 6.1 (b)).

## Decision

**A table `detector.model_events`** (migration 0003) with one row per event, in the order the events happened:

| Column     | What it holds                                                                     |
| ---------- | --------------------------------------------------------------------------------- |
| `event_id` | an identity, the order                                                            |
| `at`       | the detector's clock                                                              |
| `model`    | `shop_windows` or `shop_traces`                                                   |
| `kind`     | `loaded`, `cached`, `swapped` or `refused`                                        |
| `version`  | null: loaded from a folder                                                        |
| `sha256`   | the version's manifest, as its MLflow tag                                         |
| `previous` | for a swap, the version it replaced                                               |
| `detail`   | for `cached` and `refused`: the exception's type and text, at most 500 characters |

**The kinds:**

- **loaded:** at start, the version the alias points at now judges. With folders, the folder's files: no version, and the manifest's sha256.
- **cached:** at start, the version loaded last judges, from the cache, because the registry could not be asked or refused its version.
- **swapped:** while running, the alias moved and this version now judges.
- **refused:** a version failed its checks and is never tried again. A refusal at start comes before the `cached` event it causes.

**Written by the detector alone:**

- `Champions` (`champion.py`) collects the events of what it decides. `take_events()` hands them over once.
- The runner stores them right after the models load at start, before any line is read, and after each check, refusals included, whether or not the check swapped anything.
- A swap is stored only once the core has taken it. A window model of another window length stops the detector instead (ADR 0038), so nothing is stored then; the restart's start stores what it loads.
- The detail is an exception's text. The registry's URL in it carries no credentials (MLflow runs without auth), and a model check's error names files.

**Not stored:** a registry that cannot be asked while the detector runs. That happens every 30 s for as long as MLflow is down, so it would flood the table; `detector_registry_errors_total` counts it.

`task detector:model-events` shows the latest 20.

## Consequences

- The API can answer "which version judged this incident, and since when". An anomaly's `model_version` gives the version; the events give its start, the version it replaced, and any newer one that was refused.
- Starting writes one more transaction. A database error there stops the detector, as every other write does (crash-only).
- The table grows by a few rows per start or champion change. It needs no retention.
- `at` is the detector's wall clock, not the lines' time: a swap happens between batches. The exact minute a version began judging is the first `window_scores` row with its `model_version`.
- The tests empty the table between tests, as they do the detector's other tables.

## Alternatives considered

- **MLflow only.** That means no history of the alias, no refusals or cache fallbacks, and nothing for the folders mode. The user chose against it.
- **The detector's log lines.** They are not collected, so the detector never judges itself (ADR 0035). Collecting them only to read them back would undo that.
- **Deriving from `window_scores.model_version`.** That gives which version judged each minute, and the API can still use it. But a refusal or a fallback leaves no trace there, and neither does a version swapped in during a silent minute.
