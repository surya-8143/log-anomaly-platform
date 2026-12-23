# 66. Incidents: the chaos ground truth matched by the API, and a timeline of what happened

- **Status:** Accepted
- **Date:** 2026-12-23

## Context

Task 7.2's third page is Incidents: "list, and a detail page with the timeline, affected services, top templates, sample logs and the matching chaos ground truth".

What it has to work with:

- **`GET /api/incidents`** (ADR 0051): the newest first, filtered by status, severity, service and start, in keyset pages.
- **`GET /api/incidents/{id}`:** the incident with these parts:
  - its timeline (opened, escalated, resolved, and whether Discord was told);
  - its first 200 anomalies, in their lines' time;
  - its services' top 10 templates in its span;
  - its sample requests' lines;
  - its services' first 20 error lines.
- **`GET /api/chaos/faults`** (ADR 0054): every fault, the newest first, in pages. It has no time filter.
- **The ground truth's rule** (ADR 0043, `logad chaos-eval`), applied today only offline, to a whole campaign:
  - a fault's span runs from its injection to 120 s after it was healed;
  - an anomaly is a sign of a fault when its lines' time meets that span: a window's end excluded, a trace's last line included;
  - time to detect runs from the injection to the first sign taken into an incident (the correlator's `joined_at`).
- **The clocks:** an anomaly is placed by its lines' time, an incident by the correlator's clock, a fault by chaos-controller's. In Compose they are one machine's (ADR 0043).

## Decision

**The API matches the faults.** `GET /api/incidents/{id}` gains `faults`, its chaos ground truth:

- the faults that one of its anomalies meets by ADR 0043's rule, the oldest first;
- a fault still in place has an open span: `ended_at`, and so `until`, are null;
- a fault never injected has no start and meets nothing;
- each fault comes with:
  - `until`, its span's end;
  - `signals`, how many of the incident's anomalies meet it;
  - `first_joined_at`, when the incident took the first of them;
  - `started_by`, as in the faults list.

The match is one SQL query: the incident's anomalies joined with `chaos.faults` on the rule, grouped by fault. It counts all the incident's anomalies, not only the 200 the answer lists.

**`/incidents`** lists them, the newest first, 50 a page:

- for each: when it began (a link to it), its severity (an icon and a word), its status, how long its lines were unusual, and its services;
- the count of unusual minutes and requests, when the list is wide enough;
- filters by status, severity and service, in the address (`/incidents?status=open&severity=critical`), as Live Logs keeps its own (ADR 0065).

**`/incidents/<ID>`** shows, from the top:

- **What it is:** its severity, its status, when it began, how long it was unusual, when the first anomaly was found, when it opened and when it was resolved.
- **The chaos ground truth:** each fault behind it, with:
  - when it was injected and healed, its status, and who started it: the admin, the demo, a campaign, or the controller's own API;
  - "The incident took its first sign 34.9 s after the injection": this incident's time to detect. A negative time is shown as two clocks disagreeing, as `chaos-eval` warns.
  - With none: "No chaos fault meets its anomalies: a false alarm, or a problem chaos did not cause."
- **A timeline,** drawn in SVG (`src/charts/timeline.ts`, `timeline-chart.tsx`), in lanes:
  - **the chaos fault:** a bar while it was in place, and a hatched bar for the 2 minutes after, which still count;
  - **each service:** its unusual minutes as bars, in its colour (ADR 0064), and its unusual requests as dots. Where a lane has both, the dots sit under the bars, so a dot never hides on a bar of its own colour. A request is drawn in each service it went through.
  - **the incident:** a line from when it opened until it was resolved, or until now, with a diamond for each event.
  - The marks follow the dataviz rules, as the time charts do: spans 2 px apart and at least 3 px wide; moments as 8 px marks ringed in the surface colour; neutral inks for the fault and the incident, since the status colours are kept for states with an icon and a word.
  - A tooltip shows the item under the pointer. From the keyboard, the arrows go through the items in time order.
  - A Table button shows every item.
  - The axis writes seconds only when its ticks are under a minute apart.
- **What happened to it:** its events, each with its severity's icon and word, and whether Discord was told: sent, refused, more than an hour late, or not yet.
- **Its services,** in the order they alerted: which wrote error lines, and which had a silent minute (ADR 0041). Below them, the lines unlike any the model saw in training.
- **What its services wrote most:** the templates, each with its count and a bar in the neutral grey. That is a magnitude, not a service, so it takes no service's colour.
- **Sample requests:** each one's lines, with a link to its trace page. The trace page's back link now returns to the incident, or to the Live Logs view, it came from.
- **Error lines,** each with its trace.
- An open incident is read again every 30 seconds. An unknown ID says so.

**Also changed:**

- The trace link is now a shared component.
- The page shows "Loading the page…" while the first page's code arrives: React Router warned that a lazy route had nothing to show then.
- Messages in tables break between words, not inside them.

**Tests.**

- **API:** 8 new pytest tests, against Postgres:
  - which faults meet and which do not: one long before, one never injected, one still in place, another incident's anomaly;
  - the rule's edges, a millisecond either side: a window's end, a trace's last line, the span's end;
  - who started a fault.
- **Dashboard:** 21 new Vitest tests:
  - the timeline's arithmetic: span, order, bar widths, rows in a lane;
  - lengths of time, and the axis's seconds;
  - the filter in the address and the query;
  - the back links;
  - who started a fault, and the time to detect;
  - Discord's words;
  - the lanes, the fault's bar and margin, a fault still in place, minutes against requests, colours, and the incident open or resolved;
  - the services, the sample requests, and ordinal numbers.

**Checked by eye.**

- **What ran:** platform-db and Redpanda from the images on the laptop, the API from source, and Vite.
- **The data:** the database's 32 incidents and 39 faults from the chaos campaigns of 2026-12-21.
- **How:** headless Edge, at 1280 and 760 px, light and dark.
- **What was looked at:**
  - an incident with two faults, error_spike and then slow_payments, each found within 35 s;
  - a critical incident with no fault: a false alarm, or a problem chaos did not cause;
  - the tooltip by keyboard and by pointer;
  - the table;
  - a filtered list, an empty filter and an unknown ID;
  - a sample request's trace, and back.
- **Found and fixed:**
  - request dots hid on their own service's bars;
  - the "any" filter labels were capitalized word by word;
  - the list overflowed sideways at 760 px;
  - messages broke inside words;
  - the chart's description named a fault when there was none;
  - the first load's React Router warning.

## Consequences

- An incident's page says whether chaos caused it, and how long the platform took to notice. That is the number the Chaos Lab (7.2 e) times live.
- **Thirty-seven planted bugs were caught:**
  - **11 in the API's match:**
    - the rule's edges: a window's end included, a trace's last line excluded, the span's end excluded;
    - no margin, or 60 s;
    - a running fault never met;
    - the last sign instead of the first;
    - every incident's anomalies counted;
    - the order;
    - `until` without the margin;
    - who started it dropped.
  - **26 in the dashboard,** run with the shell set to UTC as in CI. Among them:
    - no room around the span;
    - lanes ordered before time;
    - bars with no gap;
    - a minute written in seconds;
    - an unknown status let through;
    - the cursor dropped;
    - a back link to anywhere;
    - the time to detect from the request instead of the injection;
    - a running fault drawn to its planned end;
    - another service's anomaly in a lane;
    - colour by lane;
    - an open incident ending when it opened;
    - silent taken for errors.
- **The rule now has two copies:** Python in `logad chaos-eval` (`DEFAULT_MARGIN_S`, `Signal.meets`) and SQL in the API (`FAULT_MARGIN`, `incidents._meets`). Both are tested on its edges, and each names the other in a comment: a change to the margin or the rule must change both.
- **What the tests do not see:** the pages themselves. The screenshots checked them this time; the component tests of 7.4 will from then on.
- **Logs from another day:** anomalies are drawn at their lines' time but the incident at the correlator's clock, so logs replayed from another day would put the two far apart. Today the shop's traffic is live, so the clocks agree.
- **The list does not say which incidents chaos caused.** That would need the match for every row; it can come later, if wanted.
- Nothing was downloaded. The first download is unchanged at 404 KB (127 KB gzipped); the incident page's code (16 KB) comes when it opens.

## Alternatives considered

- **Matching in the browser,** from `/api/chaos/faults`: it has no time filter, so the page would read every fault, page after page, and keep a third copy of the rule, in TypeScript.
- **A time filter on `/api/chaos/faults`,** with the match in the browser: still a copy of the rule there, and `signals` and `first_joined_at` would need every anomaly, not the first 200.
- **The match written by the correlator,** when an anomaly joins: the ground truth is chaos-controller's, and the correlator should not depend on it. A fault healed later also changes the span, so the match would need writing again.
- **A chart library's Gantt chart:** ADR 0064 chose SVG with d3's scales; one more chart in the same style needs only the scales.
- **One lane per anomaly kind** instead of per service: a service's colour would then be shared by two lanes, and "which service went wrong first" is the question the page answers.
