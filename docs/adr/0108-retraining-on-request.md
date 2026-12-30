# 108. An admin asks for a retraining by a button, and every run is kept

- **Status:** Accepted. Adds a third job to [ADR 0107](0107-the-retraining-by-the-clock.md).
- **Date:** 2026-12-30

## Context

The models learn anew each Sunday by themselves ([ADR 0107](0107-the-retraining-by-the-clock.md)). Two things were missing:

- **Starting it now.** After a change to the shop nobody wants to wait until Sunday. So far that takes a command on the server.
- **Knowing what came of it.** The dashboard shows how each new version fared. A run that trained nothing, as there was too little to learn from, or one that failed left no trace but its own log.

The button sits in the dashboard, so its request goes to our API. The API faces the internet. If it could start programs in the cluster, then so could anybody who broke into it.

## Decision

**1. The API only writes the wish down.** The button "Retrain now" on the page "Models" adds a row to a table, `api.retraining_requests`. The API needs no new right for that. Only the admin has the button, and the API refuses anybody else. One wish can wait at a time.

**2. A job in the cluster looks for a wish every five minutes.** It is the same command as on Sundays, with `--by admin`. If nobody asked, it ends after a few seconds. On a laptop there is no such job: the page says that `task ml:retrain` does it.

**3. Every run is a row of `detector.retrainings`:** who asked for it, when it ran, how it ended and why.

| Status    | Meaning                                                                    |
| --------- | -------------------------------------------------------------------------- |
| `running` | It is at work.                                                             |
| `trained` | Both models were trained. The row says how each exam ended.                |
| `nothing` | Too little to learn from. It says what was missing. This is not a failure. |
| `failed`  | It says why.                                                               |

A dry run changes nothing and is not kept.

**4. Any run that begins after a wish answers it,** also Sunday's, and one that somebody types. The row names the wish. So a wish never starts a second training for nothing. One that comes while a run is at work waits for the next run, as that one may have read its data already.

**5. A failed run has answered the wish too.** The job does not try again: the admin sees why it failed and can press the button again. Otherwise a mistake in the settings would start a new failure every five minutes, for ever.

**6. What a failure says is chosen.** Everybody who signs in can read the page, visitors of the demo too. Our own errors are shown in their words, as they are written for people. Of an error from anywhere else only its kind is shown, as its text could hold an address or a password.

**7. A run that was cut off,** for example by a restart of the machine, cannot write how it ended. The next run marks it as failed. Until then the API calls it failed as soon as it is older than the 30 minutes that Kubernetes gives such a job. For that long it still looks as if it were at work, and the button is off.

## What was checked

**In a cluster on the laptop,** with the button pressed in a browser:

- **The job came by itself** after 91, 271 and 269 seconds. The page then showed what came of it, without a reload.
- **Three answers in a row,** as the database filled: "the detector has kept no minutes", then "0 faults of chaos to try the models on, and 6 are needed", and with 28 recorded hours a real training. That took 21 seconds. One new model passed its exam (2.4 false alarms an hour instead of 5.3) and went on trial, the other was turned down.
- **A look for nothing** took 8 seconds from the start of the job to its end, and 127 MB for that time.
- **A run that was killed halfway** was not tried again. The next run marked it with "it was cut off", trained, and answered the next wish.
- **With MLflow away** the job waited two minutes and gave up. The page said "MLflow is not reachable".
- **A wrong word was found:** an older run still said that its version "is on trial" when a newer one had taken its place. It says "went on trial" now.

**By tests:**

- **Two clicks at the same moment** store one wish: the second waits until the first is stored, and then sees it.
- **The API's rights:** a test tries the button's request as a visitor, as the demo account and as the admin. Another one makes sure that the API's role can still write to no table but its own.
- **The words on the page and the chart agree:** tests compare "every five minutes" with the job's timetable, and the API's 30 minutes with the job's limit.
- **On a phone** the column that matters was off the screen at first. "Who" and "how long" are folded under the date there now.
- **Planted mistakes:** 78, one at a time, in the history, the API, the page and the timetable. Two were missed at first: a run that writes its end over all earlier ones too, and one that does not keep what it learned from. Both have a check now, and all 78 are noticed.

## Consequences

- **The admin waits up to five minutes,** then about a minute for the training. After that the page shows the exam. A new version still needs its day of silent watching ([ADR 0106](0106-shadow-mode-and-promotion.md)): the button cannot skip that.
- **A retraining replaces the version on trial,** also one that has watched for 23 hours, if a new one passes the exam. That was so before, but a button makes it easier.
- **A small program starts 288 times a day** and mostly finds nothing. It takes some seconds and holds no memory in between.
- **The history also tells of the weeks without faults:** "0 faults of chaos to try the models on, and 6 are needed". So far only a log said that the shop had been too quiet to learn from.
- **The history is in the nightly backup,** and so are the wishes. Both come from the same copy, so they fit together after a loss.
- **`logad` on a laptop needs the new detector,** which makes the table. It says so if the table is missing.

## Alternatives considered

- **The API starts the job in Kubernetes.** The training would begin at once. But the part that faces the internet would hold the right to start programs, and it would need another way for a laptop, which has no Kubernetes.
- **A program that always runs and waits for wishes.** It would hold about 200 MB all day for a button that is pressed once a week.
- **The hourly job looks for wishes too.** One job less, but up to an hour of waiting after a click.
- **Kafka carries the wish,** as it does the logs. The program at the other end would have to run all the time as well, and "is one waiting?" is a question for a table.
- **The history as more kinds of model event.** Those belong to a model and a version. A run that trained nothing has neither.
- **Settings beside the button,** such as from when on to learn. The command has them, for somebody who knows what they do.
