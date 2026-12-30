# Model card: the shop's live models

The two models that judge the demo shop's logs while they are written. The model for the public benchmark has [a card of its own](model-card.md).

|                    | Window model: `shop_windows`                                                                           | Trace model: `shop_traces`                                 |
| ------------------ | ------------------------------------------------------------------------------------------------------ | ---------------------------------------------------------- |
| **It judges**      | one minute of one service                                                                              | one request, through all services                          |
| **Method**         | PCA residual, one model for each of the three services                                                 | a list of the patterns that normal requests have           |
| **It alerts when** | the minute lies too far from what normal minutes look like                                             | the request's lines are a set that no normal request wrote |
| **Files**          | an ONNX file of 3 to 8 kB for each service, `windows.json`                                             | `traces.json`: 15 patterns made of 32 kinds of lines       |
| **Why this one**   | [ADR 0033](adr/0033-shop-window-model.md), [ADR 0095](adr/0095-what-the-window-model-must-not-mind.md) | [ADR 0034](adr/0034-shop-trace-model.md)                   |

This card describes the version in this repository. The [retraining](adr/0105-retraining-and-its-gate.md) makes newer ones, whose numbers are on the dashboard's page "Models".

## Input and output

- **The window model** reads how many lines of each kind the service wrote in the minute, how many were errors, warnings and requests, and how long the requests took. It returns a score. The threshold is just above the highest score of normal minutes that were kept out of the training.
- **Two rules come on top:** a minute without any line, and a line of a kind never seen in training, always alert.
- **The trace model** reads the kinds of lines that one request wrote, and how many of each. Their order does not count, as the clocks of several programs do not agree to the millisecond.
- **No text, name or address reaches the models,** only kinds of lines and their counts.

## Training

One day of the shop's normal traffic, 16 to 17 December 2026: 1,414 minutes and 216,524 requests, with no fault put in. The first three quarters train, the last sets the thresholds. No fault trained the models or set a threshold.

## Results

| Test                                                                     | Window model                                 | Trace model            | Source                                                               |
| ------------------------------------------------------------------------ | -------------------------------------------- | ---------------------- | -------------------------------------------------------------------- |
| Faults put in by hand on 16 December                                     | 10 of 12                                     | 10 of 13               | [windows](results/shop-windows.md), [traces](results/shop-traces.md) |
| The same, by the model that was compared with it                         | Isolation Forest: 1 of 12                    | LogBERT-lite: 10 of 13 | the same                                                             |
| Normal minutes of 30 other hours that alert                              | storefront: 6 of 1,785                       |                        | [ADR 0095](adr/0095-what-the-window-model-must-not-mind.md)          |
| Both together, in a campaign of 24 faults on 21 December (first version) | 23 found, half within 35 s, 1 false incident |                        | [chaos evaluation](results/chaos-eval.md)                            |
| Both together, in a campaign of 12 faults on Kubernetes (this version)   | 11 found, half within 34 s                   |                        | [ADR 0095](adr/0095-what-the-window-model-must-not-mind.md)          |

## Use

- **For:** noticing outages, slowness and crashes in this shop, with a person who looks at each incident.
- **Not for:** another system without training on its own logs. Not for attacks: nobody tried whether it sees any. Not for doing something by itself, such as starting a service again.

## Known weaknesses

- **What is not in the logs is not seen.** A database outage in the quietest minutes of the simulated night was missed: no customer met it.
- **Slow leaks are found late,** after 98 seconds in the median: a memory leak shows mostly when the service dies of it.
- **A slower machine looks like a slower shop.** Request times count as varying by at least 5 ms, so another laptop is fine. But on a laptop that does other work, 5.5 minutes of an ordinary hour alert, and with a model trained there 2.4 ([ADR 0105](adr/0105-retraining-and-its-gate.md)).
- **A planned restart alerts,** since a starting service writes lines that a running one does not.
- **A new kind of request alerts** until the models are trained with it, even if it is harmless. If strangers could reach the shop, their odd requests would alarm all day. Only the dashboard is open to the internet.
- **Rare is as good as frequent** for the trace model: whatever happened once in training is normal.
- **One day of training** knows no seasons. The [drift alerts](runbooks/alerts.md#linesdrifted) say when the shop has moved away from it.

## How it is looked after

A new version is trained each week, has to pass an exam against the running one, and then judges in silence for a day before it takes over ([how](architecture.md#two-models-for-two-kinds-of-trouble)). Each step is on the page "Models". `task ml:gate` fails a pull request that makes the training worse ([ADR 0083](adr/0083-quality-gate-for-the-models.md)).
