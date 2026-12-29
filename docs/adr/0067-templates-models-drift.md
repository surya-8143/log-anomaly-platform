# 67. Templates and Models, and drift read from the scores the detector keeps

- **Status:** Accepted. [ADR 0103](0103-drift.md) adds the template mix, the metrics and the alerts.
- **Date:** 2026-12-23

## Context

Task 7.2's fourth part is two pages:

- **Templates:** "catalog, frequency, first seen".
- **Models:** "versions, metrics, champion/challenger, drift charts".

What the API already gives:

- **`GET /api/templates`** (ADR 0051): every pattern log-ingestor's parser learned, by ID, with when it was first seen and its lines in a span that ends at the newest log line (24 hours unless asked, at most 7 days), in pages of at most 200.
- **`GET /api/models`** (ADR 0053): MLflow's registered models with their aliases, each version's tags and evaluation, and `running`, the newest of the detector's events that put a version to work. 503 when MLflow cannot be asked.
- **`GET /api/model-events`:** the detector's events, the newest first.

What the data holds, read on 2026-12-23:

- **25 templates:** 22 learned in the first hour (2026-12-15), two more on 12-16 and one, "unexpected error", on 12-21. 504,000 log lines over 7 days; log-ingestor keeps 7 days (task 4.5).
- **Scores:** `detector.window_scores`, every scored minute with its score, threshold and model version: about 380 minutes for each service, all on 2026-12-21, the day of campaign 4. The thresholds differ by service (2.0, 2.03, 4.38) and can differ by version.
- **Each shop model's `baseline` tag:** the span of the data it was trained on (2026-12-16 14:35 to 12-17 14:25 UTC).
- **No model events:** the detector last ran on 12-21, and it records them since #66 (12-22).

Drift is what Phase 12 measures (task 12.1):

- the rate of new templates;
- the shift of the template mix against the training data's (Jensen–Shannon divergence);
- the shift of the anomaly scores.

Each becomes a Prometheus metric with an alert. The second needs the training data's template counts. The model's manifest keeps only each service's training keys, and the training span's lines are deleted after 7 days.

## Decision

**Two of the three drift signals now, from data the platform keeps.** The template mix waits for 12.1.

**`GET /api/drift/scores`** (`drift.py`), for anyone signed in. It returns each service's scores over a span, in bins:

- **The span:** the week up to the newest scored minute unless asked, at most 90 days.
- **A score is read as a share of its threshold:** score ÷ threshold, so 1 is the alert line. Minutes judged by versions with other thresholds then compare.
- **Only the minutes outside every chaos fault's span count.** These are the shop when nothing is broken on purpose. It is the rule `logad chaos-eval` uses to count false alarms (ADR 0043): a minute meets a fault's span when it ends after the injection and starts no later than 120 s after the healing. A minute that alerts there is a false alarm, or a problem chaos did not cause. The minutes left out are counted.
- **A bin** has its counted minutes' median, 95th percentile (interpolated, as Postgres's `percentile_cont`) and highest share, the alerts among them, and the model versions that scored its minutes.
- **Bins are 1, 3, 6 or 12 hours, or a day:** the shortest that keeps the span to 168 bins. They start on the reader's clock (`offset_min`, its offset from UTC, −720 to 840), so that India's hours start at its own :00, not at half past. `since` moves back to the start of its bin.

**The rule in one place in the API.** `ground_truth.py` holds `FAULT_MARGIN` and `meets_fault(start, end, window=...)`. Both the incident's faults (ADR 0066) and the drift chart use it. It replaces `incidents._meets`; `logad chaos-eval` keeps its own copy in Python, and each names the other.

**The Templates page (`/templates`):**

- **The catalog:** every template, page after page, at most 10 pages (2,000). Each shows its ID, its pattern (each `<*>` marked), when it was first seen (and widened, if it was), and its lines in 1 hour, 24 hours or 7 days, with a bar and a share. A share under 0.1 % says "<0.1%", never "0%".
- **In the address:** the span, the order (most lines, newest first, or the order learned, ties by ID) and a find by words or ID (`/templates?span=7d&sort=newest&find=payment`).
- **When each was first seen:** a step line of the templates known over time, the first drift signal. It rises at each new template.

**The Models page (`/models`):**

- **Each registered model:**
  - its champion and challenger;
  - what the detector runs: "the champion", "not the champion", "a copy from a folder", or "no record";
  - a table of its versions with their evaluation (F1 and average precision on validation and test, chaos faults caught on the dev set) and thresholds;
  - every other tag, folded away.
- **The challenger against the champion,** metric by metric, with the difference: what a promotion would change.
- **Templates newer than its training data:** for a model whose champion has a `baseline` tag, the templates first seen after it. The model has never seen their lines.
- **Drift:**
  - each service's alerts outside chaos faults, its normal minutes and its highest share;
  - two charts, the median ("a typical minute") and the 95th percentile ("a busy minute"), a line for each service in its colour against the alert line;
  - 24 hours, 7, 30 or 90 days;
  - each chart has its table.
- **What the detector did:** its events, 20 at a time.
- **When MLflow cannot be reached:** the page says so. The drift and the events, which do not need it, still show.

**Charts (ADR 0064):**

- `TimeChart` gains a `ratio` scale: a true log axis with a tick at each power of ten from the smallest share's (at least 0.001) to the highest's, and 0 drawn at the bottom. The Overview's `log` scale is symlog from 0: a typical share (0.03 to 0.5) would sit in its bottom few pixels.
- It also gains step lines, a format for its numbers ("0.25×", two figures), and a dot where a value has no neighbour. A line through one point draws nothing, so a lone bin was invisible. The Overview gets the dots too.
- `Part`, `Fact` and `Table` move from the incident page to `components/page-parts.tsx`.

**Checked by eye:** headless Edge over its DevTools protocol, on the data above, at 1280 and 760 px, light and dark, by pointer and keyboard. That covers the find, the empty find, a table view and the 24-hour drift.

- **What it shows:** storefront's typical minute sits at 0.3 to 0.6 of its line, and its 95th percentile was above 1 in every hour from 22:00 to 05:00 (India's time). It made 45 alerts outside any chaos fault in 262 normal minutes; orders made 11, payments 4.
- **Found and fixed:**
  - lone bins (the stack's start-up minutes) drew nothing;
  - templates with a few lines said "0%";
  - "the detector does not run it" where there is only no record;
  - "its lines" for one template;
  - a version without a threshold left an empty cell;
  - the chart's description named a template by its ID alone.

## Consequences

- The Models page answers "is the model still right for the shop?" with the data the platform already keeps. Phase 12 adds the template mix, the metrics and the alerts on top.
- **The drift chart tells false alarms from chaos:** the minutes in a fault's span are left out by the same rule as chaos-eval's.
- **Fifty-three planted bugs were caught:**
  - **21 in the API:**
    - every minute counted;
    - the 90th percentile instead of the 95th;
    - the raw score;
    - alerts in faults counted;
    - the bin boundaries;
    - the offset's sign or bound;
    - `since` not moved back;
    - the trace rule for minutes;
    - the default and longest spans;
    - the median, 95th percentile or highest over every minute;
    - nulls among the versions;
    - and in `ground_truth.py`: a 60 s margin, the margin's end excluded, open faults ended, a window's end included, a trace's last line excluded.
  - **32 in the dashboard,** among them:
    - the default order;
    - one page too many, or the last page's span;
    - a find that cares about case, or finds 1 in 12;
    - ties not broken by ID;
    - the catalog sorted in place;
    - the step line not held to the end;
    - "0%";
    - thresholds out of colour order;
    - a malformed baseline taken;
    - a version compared with itself;
    - the difference backwards, or with a hyphen;
    - a swap written backwards;
    - no gaps in the drift lines;
    - the alert line at 0.5;
    - the offset's sign;
    - one decade on the axis, or none below the least;
    - 0 taken as a share;
    - a lone point found by one side.

  Four of them were missed at first: the ID found in a longer one, ties already in ID order, a baseline with three valid dates, and 0 counted on the ratio axis. Each test was tightened until it caught its bug.

- **A bin's median and 95th percentile hide single minutes.** The highest share and the alert count say they are there, and the incidents show each one.
- **The week's default can be mostly empty:** today's scores cover one day. The 24-hour span shows it whole, and a cluster that runs all week fills it.
- **Not tested yet:** the pages themselves, as before. Those are the component tests of 7.4.
- Nothing was downloaded. The first download is 404 KB (127.6 KB gzipped), as before. The Models page's code (15 KB) and the Templates page's (5 KB, plus 2 KB both use) come when each first opens.

## Alternatives considered

- **No drift chart until Phase 12:** the plan lists drift charts here, and two of 12.1's signals need nothing the platform does not keep.
- **The template mix against the training data now:** it needs each training key's count. The manifest keeps only the keys, so every shop model would have to be trained and registered again, and the training span's lines are gone after 7 days. That is 12.1's work.
- **The drift from `/api/scores`:** it gives each bin's highest score, not a spread, at most 7 days, and it counts the minutes in chaos faults.
- **Raw scores with each service's threshold line:** a version with another threshold moves the line. A share of the threshold keeps 1 as the line for every version and every service.
- **The Overview's symlog axis:** it is linear below 1, where a typical minute's share lives.
- **Bins on UTC's hours:** India's would start at half past, and its days at 05:30.
- **Templates filtered and sorted by the API:** 25 templates, and at most a few hundred, fit one request; the browser sorts and finds them at once.
