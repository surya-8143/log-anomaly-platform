# 64. The Overview's charts: SVG drawn by hand with d3-scale and d3-shape, colour that follows the service, a log score axis, a table for every chart

- **Status:** Accepted
- **Date:** 2026-12-23

## Context

Task 7.2's first page is the Overview: service health, log volume, the anomaly score over time with the threshold line, and the open incidents.

What it has to work with:

- **`/api/scores`** (ADR 0051) answers bins per service, of a step it picks for the span. Each bin holds its start, its minutes' highest score and threshold, whether any minute alerted, and its log lines and errors. `/api/health` names the newest minute the detector scored, and `/api/incidents?status=open` lists the open incidents.
- **Scores span four orders of magnitude.** A quiet minute scores below 1, the thresholds are 2 to 4.4, and an outage scores in the thousands, as on the local day of scores. On a linear axis, the threshold and every quiet minute sit in the bottom few pixels.
- **The times are the logs' own.** A replayed day is that day, not today (ADR 0051).

On 2026-12-23 the user chose the charts' tools: SVG drawn with d3-scale and d3-shape, rather than a chart library. They also chose @tanstack/react-virtual for the Live Logs page (7.2 b), and the four d3 type packages, since d3 ships no types of its own.

The charts follow the method of the dataviz skill: pick the form first, give colour a job, run the palette validator, use thin marks, add a hover layer, give every chart a table, then render the page and look at it.

## Decision

**Drawing** (`src/charts/`):

- `TimeChart` draws SVG with React. d3-scale gives the scales: `scaleTime`, `scaleLinear` and `scaleSymlog`. d3-shape gives the line paths: straight segments for a series, steps for the threshold, which holds from one minute to the next.
- React owns the page; d3 only computes and never touches the page itself.
- The arithmetic is in `geometry.ts`, apart from React, so it is tested alone. It covers the nearest bin to a point, the breaks at missing bins, the ticks and the spacing of labels.

**Forms:**

- **The anomaly score:** one small chart per service, because each has its own threshold. The threshold is a dashed line named with its value at its right end.
- **Log volume:** one chart, one line per service, with a legend. The value is lines a minute, whatever the bin's step.
- **Single numbers are tiles:** services alerting, open incidents, log lines in the newest minute, and the newest log line.
- **The open incidents are a list**, each linking to its own page (task 7.2 c).

**The score axis is logarithmic.**

- It uses `scaleSymlog`, which is log(1 + x), so 0 still sits on the baseline.
- Its ticks are 0, then each power of ten up to the first at or above the highest value.
- A tick whose label would sit nearer than 14 px to the one kept below it is left out, as 1 is on a short chart that reaches 10,000.
- The volume axis stays linear: there, amounts are compared.

**Gaps.** Where a bin is missing (no logs, or the detector stopped), the line breaks. No line is drawn across a time with no data.

**Colour:**

- **The series colours** are the dataviz skill's reference palette: eight slots per mode, in `index.css` as `--series-1` to `--series-8`. Dark mode has its own values, not a flip of the light ones.
- **The colour follows the service, never its place in a list.** storefront, orders and payments always have slots 1 to 3. Any other service follows by name, and past the eighth slot it gets the chart's grey.
- **Validated** with the skill's script, all pairs:
  - light mode, slots 1 to 3 on `#ffffff`: pass, with a contrast warning: orange is 2.88:1 and aqua 2.54:1 against white;
  - dark mode, on `#171717`: all pass.
- Because of that warning, a line's colour is never the only way to read it. The chart's title or legend names it, the tooltip writes its value, and the table has every number.
- **Status colours** (good, warning, serious, critical) are their own four, never used for a series. They come only with an icon and a word (`Status`). An incident's severity maps to them: minor to warning, major to serious, critical to critical.

**Marks:**

- 2 px lines, and a hairline grid.
- The threshold is 1.5 px, dashed 6 4, in the reference grey.
- A dot of radius 4 px ends each line, with a 2 px ring of the surface's colour.
- Each series is named with its newest value at its right end, but only when every end label sits at least 14 px from the others. A chart of more than one series has a legend.

**Reading the values:**

- A crosshair snaps to the nearest bin and shows one tooltip with every series' value.
- The chart can be focused: the arrow keys move a bin, Home and End go to the first and the newest, and Escape hides it. Focus starts at the newest bin.
- Every chart has a Table button (`aria-pressed`). It shows the same numbers, newest first.
- While a new span loads, the old chart stays, dimmed (`keepPreviousData`).

**Times and numbers:**

- The span ends at the newest minute the detector scored, not now, so a replayed day shows that day. The spans are 1 hour, 6 hours, 24 hours and 7 days, the longest the API answers.
- Times are in the reader's own locale and time zone, in 24 hours everywhere on the page. The time axis writes the date at midnight.
- Numbers are written in English, as the rest of the page is: in full under 10,000, compact past it, and one style for a whole axis.

**Tests.** Vitest, in Node, 16 tests:

- the nearest bin, a tie going to the earlier one;
- breaks at missing bins, and only there;
- the times and the top of the axis;
- the log ticks and their spacing;
- labels apart;
- numbers and times;
- colours by service, and the grey past the eighth slot;
- the span up to the newest scored minute;
- the score against its threshold;
- the volume a minute.

The tests' clock is `Asia/Kolkata` (`test.env.TZ`), away from UTC by a half hour too. That way, a test of local midnight means the same on a laptop and in CI, whose machines run in UTC.

**Checked by eye.** A throwaway Node script drove the Edge that comes with Windows, headless, over its DevTools protocol (no download). It used the real API, the local platform-db's day of scores and Vite's dev server. It took screenshots at 1280 and 760 px: light and dark, a hover, and a table.

They showed four things to fix, all fixed:

- the linear score axis squashed the threshold into the bottom pixels: now a log axis;
- the time ticks mixed "06 AM" with "Tue 22": now 24-hour times and the date at midnight;
- the 0 and 1 ticks touched: now the spacing rule;
- the page's times were in 12 hours: now 24, as the axes are.

The script was not kept. Component tests come in task 7.4 and the end-to-end test in 8.1.

## Consequences

- No chart library to learn or keep up to date, and every choice of the drawing is in our own code. The legend, the tooltip and the keyboard are ours to look after too.
- Fifteen planted bugs were caught by the tests. One of them, labels apart only past the gap, was caught only after a test at exactly 14 px was added. The bugs:
  - a colour by place in the list;
  - no break at a missing bin, and a break between neighbouring bins;
  - the later bin on a tie;
  - one power of ten too many;
  - ticks spaced from a tick left out;
  - labels apart only past the gap;
  - an axis topped at 0;
  - midnight in UTC;
  - a 12-hour clock;
  - a bin's end a minute short;
  - compact numbers only past 100,000;
  - the span ending now;
  - the threshold drawn from the score;
  - lines a bin rather than a minute.
- **What the tests do not see:** the page itself. Removing `scale="log"` or a table from `overview.tsx` would pass. The screenshots checked it this time, and the component tests of 7.4 will check it from then on.
- The bundle grew from 409 KB to 475 KB of JavaScript, 150 KB gzipped. It can be split by page once 7.2 is done.
- What was downloaded, all on D: in `node_modules/`: 14 packages, 1.25 MB:
  - d3-scale 4.0.3 and d3-shape 3.2.1 with what they use (d3-array, d3-color, d3-format, d3-interpolate, d3-path, d3-time, d3-time-format, internmap), ISC;
  - `@types/d3-scale`, `@types/d3-shape`, `@types/d3-path` and `@types/d3-time`, MIT.
- At 760 px the sidebar still takes 224 px. The page for a phone is task 7.3's.
- In light mode, orange and aqua stay below 3:1 against white. A fourth service or a change of palette needs the validator run again.

## Alternatives considered

- **A chart library: Recharts, visx, ECharts or Chart.js.** The user chose SVG with d3. Recharts and Chart.js bring their own tooltips, legends and ways of being styled, to bend to the palette and the keyboard rules. ECharts draws on a canvas, with its own text for screen readers and about 1 MB of code. visx is d3 split into many packages, much as here, with more of them to download.
- **A linear score axis.** Tried first: on the 24-hour span, every quiet minute and the threshold sat in the bottom pixels.
- **A linear axis cut off at, say, ten times the threshold.** It would hide how much higher an outage scores.
- **Every service's score on one chart.** Three thresholds make six lines on one chart, and the colours would have to tell each line from its own threshold.
- **The score over its threshold** (1 = the threshold) for all services on one chart. It is easy to compare, but it is not the number the detector, the API and the alerts write. It can be added as another view if the per-service charts prove too tall.
- **Playwright for the screenshots.** Its browsers are a download of a few hundred megabytes, and Edge is already on the laptop. Playwright comes in task 8.1, for the end-to-end test.
