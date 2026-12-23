# 70. The dashboard's pages: their states, the keyboard, and phone widths

- **Status:** Accepted
- **Date:** 2026-12-23

## Context

Task 7.3 (b) is a pass over every page, after the frame of part (a) ([ADR 0069](0069-dashboard-frame.md)). The pass looked at three things: loading, empty and error states; keyboard use; and phone widths.

**How the pages were looked at.** Headless Edge, driven over its DevTools protocol, against the API and Vite with the recorded data:

- 12 views at 390, 760 and 1280 px, light and dark: every page, a detected, a missed and an unjudged fault, and an unknown address;
- what sticks out sideways, and the tap targets under 24 px;
- the Tab order at 1280 px, with the stops that show no focus ring;
- at 390 px, each page with its API requests held (loading) and refused (error).

Nothing scrolled the page sideways at any width. No page threw. Every Tab stop showed a ring. What was wrong:

- **A failed refresh blanked a page's data.** TanStack Query v5 keeps a query's data when a refresh fails, but gives it the status `error`. Every page asked "an error?" before "data?". So when the API blinked, a poll (every 4 to 30 s) or the tab shown again replaced the page's data with one red line. On a monitoring page, that is when the reader needs the last answer most.
- **No way to try again but reloading the page.**
- **A service that is down took 9 s to say so.** On this laptop, Windows takes about 2 s to refuse a connection. The API's 503 for MLflow was retried twice, a second and two seconds apart, so "Asking MLflow…" spun for about 9 s.
- **The Overview and an incident's page lost their heading** while loading or failing: only the spinner or the error showed.
- **Live Logs and the keyboard.** Every line was a Tab stop. The list draws more lines as the focus moves down it, so Tab went through up to 5,000 lines (76 stops in the first screen). At 390 px the message had about 9 characters, and each line's button was 16 px tall.
- **Phones:**
  - the Incidents, Templates and Recent faults tables squeezed their main column or scrolled sideways;
  - an incident's facts and the Chaos Lab's ran one per row, a screen of them;
  - the Overview's tiles took a screen in one column.
- **"The next 50" buttons were disabled while they read,** which drops the keyboard's focus to the page.

## Decision

**A query's part of the page goes through `Answer`** (`components/states.tsx`). It shows one of four states, which `stateOf` (`states-data.ts`) picks:

| State    | When                           | What shows                                                                            |
| -------- | ------------------------------ | ------------------------------------------------------------------------------------- |
| waiting  | no answer yet                  | the spinner and its words                                                             |
| refused  | a failure, and nothing to show | the API's words, or the page's own for an error it knows (a 404, a 503)               |
| answered | data                           | the data                                                                              |
| stale    | data, and asking again failed  | the data, under "Shown as the API answered at 10:42:13: asking again failed." and why |

- **Data borrowed from another question counts as nothing to show.** This is `placeholderData`, such as the previous span's charts while a new span loads. Once its own request fails, it is refused: the old span's charts would answer another question.
- **"Try again" comes with a refusal and with the stale note.** It is left out when the request itself was refused (a 4xx but 429), since asking again would be refused again. It is never disabled while it asks.
- **What is asked again at once** (`retryAtOnce`, at most twice, as before): no answer, or a 5xx but 503. A 503 is the API saying that a service it asks is down, which a second later will not change. The reader's "Try again" may still ask, once the service is up. The pages' own retry rules are gone.
- **A page's heading stays** while it loads or fails.

**Live Logs and the keyboard:**

- The list is one Tab stop. ↑ and ↓ move between the lines, Home and End go to the first and the last, Enter opens one and Escape goes back to the list, as in a list box.
- Moving to a line pauses the stream, as opening one does: the line would otherwise scroll away under the new ones.
- The lines' trace links leave the Tab order: an opened line has its own.
- The keys are written under the list, which names them for a screen reader (`aria-describedby`).
- Below 28rem of list, the message has a line of its own under the time, the service and the level. Each line's button fills its row, 32 px or more.

**Phones:**

- **Facts** (`FACTS`) are at least 9rem wide: two to a row at 390 px, more as the page widens.
- **The Overview's tiles** go two to a row.
- **Tables fold** their secondary columns while the table is under 32rem (`Table`'s `folded`, `FOLDS`, `Folded`). Those columns hide, and their values become a grey line under the row's first cells:
  - Incidents: the status and how long it was unusual;
  - Templates: when each was first seen, and its share of the lines;
  - Recent faults: when, how long, the status and who started it.
- **A chart's table view still scrolls sideways:** its numbers need rows and columns, which WCAG 1.4.10 allows for a data table.

**"The next 50" buttons** stay enabled while they read (`aria-busy`), and ignore a second press.

## Consequences

- **A blink of the API leaves every page as it was,** with a dated note and Try again. A part whose service is down says so at once, and says what still works.
- **Live Logs takes 12 Tab stops** at 1280 px, the list one of them, where it took 76 and more. On a phone, each line shows its message.
- **On a phone,** the main tables fit without scrolling sideways, and the facts take half the room.
- **Not changed:**
  - The score charts keep 112 px for their end labels at 390 px. A two-line threshold label would win 37 px, and the plot, half the card, reads.
  - Table links of 19 px stay. They pass WCAG 2.5.8 by their spacing: rows are at least 32 px apart.
- **Checked:**
  - **Vitest:** 162 tests pass (15 new). Thirteen planted bugs were caught:
    - in the retry rules: a 503 retried, a 500 not, a 429 or a 404 offered Try again;
    - in `stateOf`: borrowed data shown after a failure, waiting never shown;
    - in the keys: past either end, Down from the list to the last line, Home to the second, no lines, PageDown taken;
    - in the fold: its words for a fault in place, who started it.
  - **Headless Edge, 14 checks:**
    - in Live Logs, the list takes the focus; Down goes to a line and pauses; Down, Up, Home and End move; Enter opens; Escape goes back; only the opened line's link is in the Tab order;
    - on the Overview, a refresh refused keeps the tiles and the charts with their notes; a new span refused shows the refusal, not the old charts; Try again brings them back; the note goes once a refresh works.

    The browser found what the unit tests did not. `Answer` first asked "no data?" before "refused?", so a refused new span spun for ever: once its request fails, TanStack Query drops the borrowed data. The component tests of 7.4 should hold `Answer` itself.

  - **The audit runs with browser extensions off.** One installed into new profiles on this laptop added 20 Tab stops to every page of the first numbers.
- **The first download grows by 3.9 KB** (1.3 KB gzipped), to 417 KB (132 KB).

## Alternatives considered

- **The error in place of the data** (before): a monitoring page went blank when the API blinked.
- **One banner in the frame, "the API cannot be reached":** parts fail for different reasons (MLflow, chaos-controller, the API), and each says its own.
- **Retrying a 503 at once:** the API had already waited for the service, so the reader waited 9 s for the same answer.
- **Every log line a Tab stop** (before): a virtual list has no end to Tab through.
- **Each table row a card on phones:** a second markup for every table, and the header lost. The fold keeps one table.
- **Hiding a phone's secondary columns:** their values would be gone.
