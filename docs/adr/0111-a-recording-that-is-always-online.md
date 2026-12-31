# 111. A recording that is always online

- **Status:** Accepted. Beside [the link from the laptop](0110-a-link-from-the-laptop.md), which is live but works only while the laptop is on.
- **Date:** 2026-12-30

## Context

A resume needs an address that works whenever somebody opens it. The platform cannot give one: it needs about 6 GB of memory, the free machine for it is put off ([ADR 0097](0097-the-machine-at-oracle.md)), and the laptop is often asleep.

What a visitor wants to see is short: something breaks, and the platform notices. That can be recorded once and shown to everybody. But a video shows only what its maker clicked, and a page with invented data proves nothing.

## Decision

**The website is the real dashboard, answered by a recording of a real outage.** A visitor clicks through every page, reads the log lines, follows a trace and watches the incident open and close, as it was on that day. It is on GitHub Pages: [surya-8143.github.io/log-anomaly-platform](https://surya-8143.github.io/log-anomaly-platform/).

**The dashboard's code is not changed for it.** A page of its own, `dashboard/replay.html`, first puts the recording in the place of three things that a browser gives a page, and then loads the dashboard:

| The page uses | and gets                                                                                                     |
| ------------- | ------------------------------------------------------------------------------------------------------------ |
| `fetch`       | the API's answers of that moment. Lists are filtered, ordered and cut into pages by the API's own rules      |
| `WebSocket`   | the live feed: each log line when its moment is played                                                       |
| `Date.now`    | the time of the recording. So every time on the page is the real one, and nothing had to be moved to "today" |

**It never pretends to be live.** A bar at the bottom says that this is a recording, and of which day. It tells what is happening, and jumps to the outage, to the alarm and to the end. The Chaos Lab's button for the database outage goes to the moment when that fault was started. For the other faults, a password or anything else that was not recorded, the page is told so.

**The recording is made by a program, not by hand.** `task replay:record` signs in as the demo and does only what the demo may: it reads what the pages read, listens to the live feed, and starts one database outage. It notes when it saw each thing. All that one look at the platform found gets one moment, so that no list is ahead of its page. The program writes the file only if no line is missing, compared with the API afterwards, and if a search for private things finds nothing (folders, e-mail addresses, tokens, passwords, addresses at home).

**The file is in the repository,** so that everybody gets the same page and can read what is in it. Files there must stay under 1 MB, and an hour of the shop's lines has 10. So rows are stored as columns, times as numbers, and what comes back often once. Nothing is lost by that; only the scores are rounded, to six figures.

**A change of the dashboard publishes the website again** (`pages.yml`). The job that publishes may write the website and nothing else, and runs none of our code.

### The recording

It is of 31 December 2026, 00:09 to 00:16 UTC: 6.4 minutes, and 1,935 log lines with those of the earlier incidents' requests, in a file of 1,007 KB. The shop's database was away for 60 seconds. The platform opened an incident 30 seconds after it went, called it critical once whole minutes were unusual, and closed it after three normal ones. The model that judged had taken over from the old one 72 minutes earlier ([ADR 0106](0106-shadow-mode-and-promotion.md)), and this was its first outage.

### What was checked

- **The answers are the API's.** 30 questions of the pages were asked of the replay and of the running platform a few minutes after the recording. 28 answers were the same, and in the other two the newest minute had moved on.
- **An incident's page is there as soon as a list shows it.** At first it was missing for 13 to 54 milliseconds, long enough for a fast visitor to be told "not found". A test on the real recording found that.
- **Every page works** in Edge, wide and on a phone, light and dark, in another time zone and after a reload. It is served as GitHub does it, and asks nothing of any other website.
- **51 planted mistakes,** of which the tests noticed 50 at first, and now all.

## Consequences

- **It costs nothing and cannot break down:** a folder of files, without a server, a database or a password. GitHub's limits are 1 GB for a website and 100 GB of traffic a month; a visit to every page takes 473 KB.
- **Nothing can be tried for real.** For that there is `task share`.
- **It gets old.** It shows the models and numbers of its day, while its pages are always today's. When the API changes what a page needs, the types fail first, and then the outage has to be recorded again.
- **A new question of a page has to be answered here too.** The tests open every page on a recording, and fail if one is refused.
- **Recording is a real outage** on the owner's platform, with a real alert in Discord, and takes about 8 minutes, in which the laptop should do nothing else.
- **GitHub counts and sees the visitors,** not we.

## Alternatives considered

- **MSW in the browser,** as the plan had it, and as our tests use it: it needs a service worker, a program that stays in the visitor's browser between visits. Three functions are less than that.
- **Made-up data:** no recording needed, and nothing proven.
- **A small server that plays it back:** free ones fall asleep, and the first visitor waits a minute.
- **The recorded times moved to today:** looks livelier, and is not true.
- **Vercel or Cloudflare Pages:** as good, but one more account.
- **Only a video:** there is one in the [README](../../README.md). Nobody can click in it.
