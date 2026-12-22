# 65. Live Logs: a live feed the page keeps open, lines kept once each in time order, a list drawn only where it shows

- **Status:** Accepted
- **Date:** 2026-12-23

## Context

Task 7.2's second page is Live Logs: "a virtualized stream with pause and filters; click a trace to see its logs across all services".

What it has to work with:

- **The live feed, `/api/ws/live`** (ADR 0056):
  - the access token goes in the first message, within 5 seconds;
  - then a `subscribe` says what to send: the logs channel takes services, levels and a trace;
  - frames come as they happen: `log`, and `missed` when the page fell behind;
  - the socket closes with 4401 when the token expires, unless a newer one is sent first;
  - a line can come more than once;
  - the feed keeps no history: "a dashboard that reconnects, or gets `missed`, fetches the gap through the REST routes".
- **`/api/logs`** (ADR 0052): filters by one service, any levels, a trace and a start time; the newest or the oldest first; at most 200 lines a page.
- **The access token** lives in the page's memory for 15 minutes (ADR 0063). The session refreshes it once for everyone who asks at the same time.
- **How many lines.** With the shop's traffic running, the services write about three lines a second, about 10,000 an hour. A page that drew every line as a row of the page would get slower the longer it stayed open.

On 2026-12-23 the user chose @tanstack/react-virtual for the list.

## Decision

**The feed** (`src/live/socket.ts`, `LiveFeed`; one per page, through `useLive`):

- It connects to `/api/ws/live` on the page's own website (`wss:` when the page is `https:`), so Vite and nginx forward it with the rest of `/api`.
- It sends the token as its first message, subscribes once the API answers `ready`, and is "live" once the API answers `subscribed`.
- **The token.** A minute before the token it sent expires, it sends a newer one. That is the page's own if a request has refreshed it meanwhile; otherwise it refreshes first. If the API cannot be reached, it tries again every 10 seconds while the old token still holds.
- **When the socket closes,** it connects again after 1, 2, 5, then every 10 seconds; the waits start over once it is live again. After a 4401 it refreshes the token first. It stops for good only when the page is signed out, or when the page goes.
- **`onSubscribed(again)`** comes after each `subscribed` answer. `again` is true on a connection that follows one that was live: the lines in between are missing.
- The frames are typed by the message contracts (`contracts/ts`, ADR 0027), from the `contracts` workspace. The dashboard is their first reader; its TypeScript accepts their `.ts` import paths.

**The lines** (`src/pages/live-logs-data.ts`):

- **History.** Once the feed has subscribed, the page asks `/api/logs` for the newest 200 lines with the same filter. Asking after the feed is subscribed means no line written between the two is lost.
- **A gap,** after a reconnection or a `missed` notice: the lines since the newest one on the page, at most 200. If there were more, a notice says so and since when.
- **Kept once each, in time order,** by time and then by event ID: a line sent twice meets its copy and only one is kept. Times are compared as microseconds: the API writes no fraction when it is zero, so the text does not sort ("…:00Z" after "…:00.5Z"), and `Date.parse` keeps milliseconds only.
- **At most 5,000 lines,** the oldest dropped: about half an hour of the shop's traffic.
- The feed's lines are drawn together, at most four times a second.

**The filter** lives in the address (`/logs?service=shop-orders&level=error`), so a view can be linked to:

- the service (one, or all) and the levels (any) go to both the feed and `/api/logs`, and a change starts the page again;
- the text box, "Find in these lines", filters only the lines on the page, by any part of the message, in any case. The feed has no text filter, and `/api/logs` searches whole words, so the box would otherwise mean two different things;
- the page applies the whole filter to every line too, because a frame sent before a change of filter can still arrive.

**Pausing:**

- The Pause button pauses until Resume.
- Scrolling up pauses, and scrolling back down to the bottom follows again.
- Opening a line pauses until Resume, since the new lines would push it out of view.
- While paused, the new lines wait, and the Resume button counts them.

**The list:**

- @tanstack/react-virtual draws only the rows in view, plus 12 on each side. Each row is measured, so an opened line can be taller.
- The newest line is at the bottom, and the list follows it.
- The columns are sized by the list's own width (container queries). In a narrow list, the trace link moves into the line's details.

**A row** shows:

- the time, to the millisecond;
- the service: its colour's key and its name, in the Overview's colours (ADR 0064);
- the level: warn and worse with an icon in a status colour (warn as warning, error as serious, fatal as critical), the others as plain words;
- the message, and a link to the line's trace.

An opened line also shows its template, every attribute, its span and event IDs, and a link to its trace.

**The trace page** (`/traces/<trace ID>`):

- It shows every line with that trace from `/api/logs`, oldest first, 200 a page.
- The top line says when it began, how long it took, how many lines and errors it has, and which services it went through.
- A table gives each line's time after the first (+ms), service, level, message and span.
- Its back link returns to the Live Logs view it came from, with the filter kept.

**Pages load when opened.** The router fetches each page's code the first time it is opened. The Overview's charts (d3) and the list's virtualizer are not in the first download.

**Tests.** Vitest, 30 new tests:

- **the feed (13), against a fake socket and fake timers:**
  - signing in, then subscribing;
  - which frames are passed on;
  - a change of channels;
  - the renewal's timing, the page's newer token, and the retries while the API is away;
  - the waits between connections, and their start over;
  - `again` only after being live;
  - the refresh after a 4401, and the stop once signed out;
  - no sign-in without a token;
  - `stop()`, and the address.
- **the lines (13):**
  - time order to the microsecond;
  - order, one copy, and the newest 5,000;
  - the filter, the address, and what the feed and the API are asked for;
  - pausing, holding and resuming;
  - the first page against a gap;
  - the notices, and starting again.
- **the trace (3)** and the new time formats (1).

**Checked by eye.**

- **What ran:** the shop, Redpanda, the ingestor and the API, from the images already on the laptop. Nothing was built. The local ingestor image was older than the database's migrations, so the ingestor ran from source (`task pipeline:ingestor`).
- **What was looked at,** in headless Edge at 1280 and 760 px, light and dark:
  - following;
  - paused by scrolling ("Resume (5 new)");
  - an opened line;
  - orders' errors from the night's chaos runs;
  - a trace: a checkout that met a database error 506 ms in;
  - a bad trace ID.
- **Found and fixed:**
  - an opened line's details opened below the list's edge: now they scroll into view, and opening pauses;
  - at 760 px the message column had no room: the columns are now sized by the list's width;
  - the list was shorter than the window;
  - the trace page's back link lost the filter.
- **The production build** was loaded too, through `vite preview`: each page's code came on its first visit and not again.

## Consequences

- The page follows the shop as it runs, survives the API restarting and the token expiring, and fills the gaps from the history.
- **A flaky test found:** PR #86's CI failed once in the API's live tests, a sign-in race in the tests themselves. It was fixed in PR #88.
- **Thirty planted bugs** were caught by the tests, with the shell set to UTC as in CI. Among them:
  - in the feed: no subscribe, renewing too late or past the token, the same token sent again, no growing waits, waits that never start over, a filter change taken for a gap, no refresh after 4401, a stopped socket still heard, reconnecting when signed out;
  - in the lines: milliseconds only, no dedupe, the oldest kept, lines with no level let through, a case-sensitive find, the levels not sent to the feed, a gap asked from the start, new lines shown while paused, the held lines dropped on resume, the first page taken for a gap, a pause kept across a change of filter;
  - in the trace: fatal lines not counted as errors, the length in microseconds, uppercase IDs;
  - in the formats: no milliseconds, one second written in milliseconds.
- **What the tests do not see:** the page itself (pausing by scrolling, following, drawing the lines together). The screenshots checked it this time, and the component tests of 7.4 will check it from then on.
- What was downloaded, on D: in `node_modules/`: @tanstack/react-virtual 3.15.4 and @tanstack/virtual-core 3.22.2, MIT, about 1 MB.
- The first download fell from 542 KB of JavaScript to 403 KB (127 KB gzipped). The Overview's code (64 KB) and Live Logs' (57 KB) come when those pages open.
- Each page that needs live frames opens its own socket. The API allows 100 per process. If one page ever needs several channels, or pages share one, the feed can move up to the app.
- Lines older than the 200 first read cannot be scrolled to on this page. The trace page and the Incidents page (7.2 c) read the history.
- Vite's dev proxy logs `ECONNRESET` when a tab with an open socket is closed or reloaded. That is the browser dropping the socket; the page saw no error.

## Alternatives considered

- **react-window or react-virtuoso.** The user chose @tanstack/react-virtual: it draws nothing itself, it measures rows of any height, and it comes from the same family as TanStack Query.
- **No virtual list, keeping a few hundred rows.** It would be simpler, but a few hundred lines are a minute and a half of the shop, too little to scroll back through.
- **The newest line at the top.** Nothing would need following, but a log reads downward, as a terminal shows it, and a trace's lines would read backwards.
- **Reading the history before subscribing.** A line written between the two would be in neither.
- **Searching the text through `/api/logs`.** It searches whole words (ADR 0050), while the feed cannot search at all, so one box would mean two things. The full search can be a page of its own later.
- **One socket for the whole app.** Only one page uses the feed so far, and a page's own socket closes with it.
- **The trace in a panel beside the list.** A page of its own can be linked to: from a line now, and from an incident's sample lines in 7.2 c.
