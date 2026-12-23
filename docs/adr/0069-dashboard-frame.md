# 69. The dashboard's frame: theme, narrow screens, keyboard, titles and failed pages

- **Status:** Accepted
- **Date:** 2026-12-23

## Context

Task 7.3 is the dashboard's UX: "dark and light themes; loading, empty and error states; responsive; keyboard-accessible". It comes in two parts:

- **(a) the frame** every page sits in. This ADR.
- **(b) a pass over each page:** its states, its keyboard use, and phone widths.

What the frame did after 7.2:

- **Themes:** the dark colours were there (`.dark` in `index.css`, the charts' validated for `#171717`, ADR 0064). Nothing switched them.
- **The sidebar:** 224 px wide at every width. On a 390 px phone it would leave 166 px for the page, and on a long page it scrolled away with Sign out.
- **The keyboard** had to Tab through the six pages' links before reaching a page. Opening another page left the focus on the link, so a screen reader did not start reading the new page.
- **Every tab was titled "Log anomaly platform",** so tabs and the history did not tell pages apart.
- **A page whose code could not be fetched,** or that threw while drawing, showed React Router's default "Unexpected Application Error!" with a stack trace and no way back. Each page's code is fetched when it is first opened (ADR 0065). After the dashboard is updated, a tab opened before the update asks for files that are gone.

## Decision

**Themes: light, dark, or the system's, kept in this browser** (`src/theme.ts`).

- The choice is kept in `localStorage` (`theme`). "The system's" is the default, and choosing it removes the key.
- **The theme is set before the first paint** by `public/theme.js`: a few lines in `<head>`, before the page's CSS and code. It puts `dark` on `<html>` by the same rule, so a dark page never flashes white. It is a file of its own, not inline, so a Content-Security-Policy of `script-src 'self'` allows it. That matters for the nginx image of 7.4. Both files say so: a change to the rule changes both.
- **While the choice is the system's,** the page follows the system as it changes. It also follows a choice made in another tab (the `storage` event).
- **The switch** is in the sidebar, under who is signed in: Light, Dark, System. It is three radio buttons drawn as one control, so the arrow keys move through them as in any radio group.
- **Status colours stay the same in both themes,** as the dataviz palette has them ("fixed, never themed"). The series and the charts' greys have their own dark steps (ADR 0064).

**Narrow screens.**

- **From 768 px** the sidebar is at the left, as before. It now stays in view while the page scrolls, with Sign out at its foot.
- **Narrower,** it folds into a bar at the top: the app's name and a menu button. The menu opens below the bar, pushing the page down. It closes on a link, on the button and on Escape; Escape gives the focus back to the button.
- The page's margin is 16 px there, 24 px from 768 px.

**The keyboard and screen readers.**

- **"Skip to content"** is the first thing Tab reaches. It slides in at the top left when focused, and moves the focus to the page.
- **Opening another page moves the focus to it** (`<main>`, which takes focus only from code), so a screen reader starts there. Changing a page's filters, which changes only its query, does not move the focus.
- **The scroll** goes to the top on a new page, and back to where it was on Back (React Router's `ScrollRestoration`).

**Titles:** each route names its page in `handle.title`, and the tab reads "Incidents · Log anomaly platform". The sign-in page is "Sign in · …" and an unknown address is "No such page · …".

**A page that could not be shown** (`PageError`, React Router's `ErrorBoundary` around the pages):

- It shows inside the frame, so the sidebar and the other pages stay.
- "This page could not be shown". When its code could not be fetched, it says why that happens: the dashboard was updated since the tab was opened, or the connection dropped. Each browser words that error its own way; the three are recognised.
- **Reload the page** and **Back to the overview**, and the error itself, folded away.
- The frame's own failure shows the same page without the frame.

## Consequences

- **The dark theme is a choice now,** and it keeps the colours the dataviz validator passed (ADR 0064).
- **A phone shows the whole width to the page.** Part (b) looks at each page at 390 px: the Overview's charts, for one, get narrow.
- **A keyboard or screen-reader user reaches the page at once,** and hears the new page when one opens.
- **An updated dashboard does not strand open tabs:** they are told to reload.
- **The rule that picks the theme is in two files,** `public/theme.js` (before the code loads) and `src/theme.ts`, which name each other. It is two lines.
- **Checked:**
  - **Vitest:** 147 tests pass. Eight planted bugs were caught: only one theme taken from storage; the system's dark followed whatever the choice; the outermost route's title; the title backwards; any `handle.title` taken; one browser's words for missing code; a refused request written as "[object Object]"; an error with no message left blank.
  - **Headless Edge** over its DevTools protocol, against the API and Vite:
    - `dark` is on `<html>` before `<body>` exists;
    - choosing Light keeps it, and choosing System removes it and follows the system's dark and light;
    - "Skip to content" is the first Tab and moves the focus to the page; opening Models moves it there and titles the tab;
    - an unknown address is titled;
    - at 390 px the menu is closed, opens, closes on Escape with the focus back on its button, and closes on a link;
    - the Templates page's code, refused, shows the page error inside the frame.

    The skip link first lost its padding (`sr-only`'s reset): it now slides in from above the top edge.
- **The first download grows by 9 KB** (3 KB gzipped) to 413 KB (130.6 KB): the scroll restoration (3 KB), the error page, the switch and the menu.

## Alternatives considered

- **An inline script for the theme:** a Content-Security-Policy would need its hash, kept in step with every change to it.
- **The theme set by React:** the page would paint light, then turn dark.
- **A theme kept by the API, for each user:** the demo's users share one account, and a choice of colours is the browser's.
- **A drawer over the page on phones:** it needs a focus trap and an overlay to be usable from the keyboard. A menu that pushes the page down needs neither.
- **Hiding the sidebar on phones with no menu:** the pages could not be reached without the address bar.
- **React 19's `<title>` in each page:** `index.html` already has one, and React would add a second.
