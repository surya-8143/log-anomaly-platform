# Record the shop's normal baseline

These are your steps for task 5.2. The models of task 5.3 learn what "normal" looks like from this run, so it must have traffic and **no faults**. Why the data takes this shape is explained in [ADR 0032](../adr/0032-shop-dataset-export.md).

**Cost:** $0.

**Time:** 12–24 hours with the laptop awake. The longer run is better: the shop's traffic follows a day squeezed into an hour (ADR 0019), so every hour repeats the quiet night and the busy evening, and more hours give more of each.

**Resources:** the shop and the pipeline use about 1.2 GB of RAM. platform-db grows by about 200 MB a day; the export of a day is about 20 MB.

## 1. Before you start

1. **Plug the laptop in, and stop it from sleeping.** A sleeping laptop stops Docker, and the run has a gap.
   - Windows **Settings → System → Power & battery → Screen, sleep & hibernate timeouts**.
   - Set **"When plugged in, put my device to sleep after"** to **Never**. The screen may still turn off.
   - Keep the lid open, or set closing the lid to **Do nothing** (Control Panel → Power Options → Choose what closing the lid does).
2. **Start Docker Desktop.**
3. **Leave chaos out.** Start only the `shop` and `pipeline` profiles. If chaos-controller is running from earlier, stop it: `docker compose stop chaos-controller`.

## 2. Start the run

```powershell
task up PROFILES=shop,pipeline
(Get-Date).ToString("s")
```

Note the time the second command prints. The traffic container (`shop-traffic`) starts once the three services are healthy, and keeps going.

## 3. While it runs

Nothing to do. To look in now and then:

```powershell
docker compose ps
```

Every service should be `Up` and `healthy`. If you want to see lines arrive, open Redpanda Console at http://127.0.0.1:8085 and look at the `logs.parsed` topic.

If the laptop slept anyway, no harm is done. Minutes in which nothing ran are left out of the export and counted in its summary. If the gaps add up to more than an hour or two, run longer.

## 4. Export it (while the stack still runs)

After 12–24 hours, export the period:

- start a few minutes after the start time you noted, so start-up is left out;
- end a few minutes before now.

Use your local time with its offset:

```powershell
task ml:export-shop -- --since 2026-12-17T09:10+05:30 --until 2026-12-18T08:50+05:30
```

A time without an offset is read as UTC. The files go to `ml/data/processed/shop/baseline/`. They are gitignored.

platform-db keeps lines for 7 days (ADR 0028), so export within a week of the run.

Then stop the stack if you like: `task down`. The data stays in platform-db's volume.

## 5. Check the summary

The command prints the summary, which is also saved as `summary.json`:

| Field                       | What to see                                                                                                                      |
| --------------------------- | -------------------------------------------------------------------------------------------------------------------------------- |
| `faults`                    | `[]`: no fault ran. If there is one, its rows are labelled, and training will leave them out; mention it.                        |
| `events`                    | Roughly 14,000 lines for every hour of the period.                                                                               |
| `idle_windows_left_out`     | Minutes in which nothing ran (sleep, Docker stopped). A few is fine.                                                             |
| `services.*.silent_windows` | 0 or a handful for each service. Many silent minutes for one service mean it was down: look at `docker compose ps` for restarts. |
| `keys`                      | A few dozen. Each is one kind of line: service, level, template, and for requests the route and status code.                     |

Then tell Claude the export is done. Task 5.2 is ticked once this baseline exists, and task 5.3 trains on it.
