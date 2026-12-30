# Testing

How this repository is tested, for someone about to change it: what to run, where a new test belongs, and what CI will ask of it.

**In short:** run the tests of the component you are changing while you work, `task test:cover -- <component>` before you push, and leave the rest to CI. Database and Kafka tests need Docker running; nothing needs an account, a key or a `.env` file.

## What to run

| When                                                   | Command                                     | Time (laptop)   |
| ------------------------------------------------------ | ------------------------------------------- | --------------- |
| While you work on one Python component                 | `uv run pytest services/correlator -m unit` | 15 s            |
| While you work on the dashboard or the storefront      | `npm test -w dashboard`                     | about a minute  |
| Before you push: one component, and what it leaves out | `task test:cover -- correlator`             | a minute or two |
| After changing a message's schema or the API           | `task test:contract`                        | about a minute  |
| Every unit test, in all three languages                | `task test:unit`                            | 7 min           |
| What CI's `test` job runs on `main`                    | `task test:cover`                           | 20 min          |
| Everything, end-to-end tests included                  | `task test:all`                             | 30 min          |

A component's name is its folder's: `detector`, `ml`, `dashboard`, `shop-payments`. The times are from a 12-thread laptop with 16 GB of RAM (2026-12-24).

## The layers

There are many quick tests, and only a few that start the whole platform. `task test:all` runs the layers from the quickest to the slowest and stops at the first that fails, so a broken function is reported before any container starts.

| Layer           | What it proves                                                                               | What it needs                                                               | Tests | Time    |
| --------------- | -------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------- | ----: | ------- |
| **Unit**        | One component's rules: a parser, a verdict, a page as the user sees it                       | Nothing outside its process                                                 | 2,552 | 7 min   |
| **Integration** | The component works with the real thing: its SQL in Postgres, its offsets in Redpanda        | Docker; Testcontainers starts Postgres, Redpanda, Toxiproxy, MLflow and k3s |   793 | 12 min  |
| **Contract**    | Every writer and reader of a message agrees with its schema; the API breaks no client        | Mostly nothing; Docker for oasdiff                                          |   235 | 1.5 min |
| **End to end**  | A database outage in the running platform becomes an incident, in the database and on screen | Docker, about 1.5 GB more memory, Chrome or Edge                            |     2 | 12 min  |

Postgres and Redpanda are never faked in a Python test that is about using them: a fake would agree with our own mistakes about SQL or offsets.

### Which layer a test is in

You don't choose it. pytest works it out ([conftest.py](../conftest.py)):

1. The test is marked `contract`, `e2e` or `perf`: that is its layer.
2. It uses the `docker` fixture, directly or through another fixture such as `database` or `kafka`: **integration**.
3. Anything else: **unit**.

So a unit test that starts needing a database becomes an integration test by itself. `pytest -m integration` picks a layer; plain `pytest` runs all but `e2e` and `perf`.

Vitest's and Go's tests need no Docker, and all run in the unit layer.

### What each component has

| Component          | Language   | Unit | Integration | Contract | What to know                                                                             |
| ------------------ | ---------- | ---: | ----------: | -------: | ---------------------------------------------------------------------------------------- |
| `platform-api`     | Python     |  145 |         395 |       60 | Mostly integration: what a route returns is what its SQL returns                         |
| `ml`               | Python     |  517 |          59 |        – | Trains tiny models on made-up data; also run on Python 3.13, which Kaggle uses           |
| `detector`         | Python     |  315 |          44 |       28 | Checked against `ml` and on recorded minutes, see below                                  |
| `correlator`       | Python     |  100 |          31 |       28 | Discord is a local web server in the tests                                               |
| `log-ingestor`     | Python     |   67 |          47 |        5 | Its test helpers for Postgres and Redpanda are used by other services too                |
| `chaos-controller` | Python     |   49 |          81 |        – | Injects real faults through a real Toxiproxy; deletes pods through a real Kubernetes API |
| `shop-orders`      | Python     |   53 |          33 |        – |                                                                                          |
| `py-common`        | Python     |   23 |           – |       97 | Every message schema against its valid and invalid examples                              |
| `log-templates`    | Python     |   16 |           – |        – |                                                                                          |
| `deploy`           | Python     |  429 |          96 |        – | Real settings of Redpanda, the Collector, Prometheus and Grafana; the charts; e2e tests  |
| `contracts`        | Python, TS |   76 |           – |       17 | The OpenAPI breaking-change check; the generated TypeScript types                        |
| `scripts`          | Python     |  286 |           7 |        – | What CI runs, such as coverage gates, scans and releases; the cluster, the server        |
| `dashboard`        | TypeScript |  300 |           – |        – | `*.test.ts` in Node, `*.test.tsx` in jsdom with the API faked at the network             |
| `shop-storefront`  | TypeScript |   89 |           – |        – |                                                                                          |
| `loadtest`         | TypeScript |   44 |           – |        – | The data and the arithmetic; k6 runs the scripts themselves                              |
| `shop-payments`    | Go         |   43 |           – |        – | Test functions; many run a table of cases                                                |

### Contract tests

`contracts/` holds a JSON Schema for each Kafka message and for the frames on the dashboard's WebSocket, each with valid and invalid examples. `contracts/parties.json` says who writes and who reads each one. A reader's test must accept every valid example and skip every invalid one through its real Kafka step; a writer's test checks what it really sends. If you add a reader or a writer, a test fails until it is in that file ([ADR 0078](adr/0078-who-writes-and-reads-each-message.md)).

The API's own contract is `contracts/openapi.json`. CI compares it with the pull request's base and fails if a client would break ([ADR 0079](adr/0079-openapi-breaking-change-check.md)).

### End-to-end tests

`task test:e2e` starts the whole stack as a separate Compose project, with its own ports, volumes and secrets, so it can run beside your own stack. Playwright does what a person would: it signs in, starts a database outage in the Chaos Lab, and watches it be detected and resolved. One test says whether the dashboard showed all that, the other whether the database holds the incident, so a failure tells you which side to look at. Most of the time is spent waiting, because an incident resolves only after three quiet minutes ([ADR 0045](adr/0045-end-to-end-test.md), [ADR 0073](adr/0073-playwright-end-to-end.md), [ADR 0082](adr/0082-one-outage-for-the-end-to-end-tests.md)).

## What CI runs

A pull request runs the tests of the components it can affect, not all of them. `scripts/affected.py` works that out from the code's imports: a change in the detector also runs the tests of the correlator, platform-api and `ml`, which use its code. The images are built, and the end-to-end tests run, when something the platform is made of changed. A page alone runs only the linters. `main` always runs everything ([ADR 0081](adr/0081-ci-runs-what-a-change-can-affect.md)), and then publishes the images ([releasing](releasing.md)).

The last job, `ci`, waits for all the others and fails if one did. It is the check that merging needs ([ADR 0086](adr/0086-one-required-check.md)).

- **To see it before you push:** `task affected`, then `task test:cover -- <the components it names>`.
- **On the pull request:** the run's summary page says which file affects each component, and has the coverage table.
- **If your code reads another component's file by its path,** a test asks you to add it to `READS` in that script. Imports need nothing.

### The Helm charts

A chart can render without a word and still be refused by a cluster, so three things check them ([ADR 0096](adr/0096-what-checks-the-charts.md)):

- **What we meant:** `test_helm.py` compares each chart with `docker-compose.yml`.
- **What Kubernetes accepts:** `test_charts_on_kubernetes.py` sends every rendered chart to a real Kubernetes API and asks what would happen. Nothing is installed. The same k3s contains the chart of Traefik, the entrance from the internet: it is rendered with our settings (`deploy/k8s/entrance.yaml`), and the test reads what Traefik would be started with ([ADR 0098](adr/0098-the-way-in-from-the-internet.md)).
- **What is unsafe:** the scan below reads the charts as Helm renders them.

What Argo CD installs from the charts on a server has tests of its own ([ADR 0099](adr/0099-argo-cd.md)): `test_argocd.py` renders each chart exactly as Argo CD is told to. It also compares the encrypted passwords in `deploy/sealed` with what the pods ask for ([ADR 0100](adr/0100-sealed-secrets.md)), and the rule in `deploy/policy` with the images that the charts use ([ADR 0101](adr/0101-only-our-images.md)). The owner's commands for the server are in `scripts/tests/test_server.py`, where SSH and kubeseal are played. The nightly backups are tried whole in `test_backups.py`: copied, sent and brought back, with a real Postgres and a storage played by nginx ([ADR 0102](adr/0102-nightly-backups.md)).

After changing a chart, run `uv run pytest deploy/tests/test_helm.py deploy/tests/test_charts_on_kubernetes.py`, about a minute and a half. It needs Docker and Helm. After changing the dashboard's nginx, run `deploy/tests/test_dashboard_server.py` too: whom it takes a visitor for.

### The machine at Oracle

`task infra:check` tests the Terraform files on an Oracle that is made up, so it needs no account and makes nothing: that the machine stays within what is free, that only the web is open to everybody, that an update never replaces the machine, and that the server cannot read or delete its backups. It takes a few seconds, and needs Terraform and TFLint. CI runs it when these files change ([ADR 0097](adr/0097-the-machine-at-oracle.md)).

### The documents

`task lint` also looks at the documents (`scripts/docs.py`): every link inside the repository has to lead to a file and a heading that exist, [the overview](adr/README.md) has to list each decision with its title, and [the runbook](runbooks/alerts.md) has to explain each alert. It is part of `lint` because a pull request with documents alone runs no tests.

### The security scans

A pull request also fails on a password or key in any commit, on an unsafe setting in a Dockerfile or a Helm chart, and on a high or critical vulnerability in an image if there is a fix for it. The run's summary page has a table of what was found ([ADR 0084](adr/0084-security-scans.md)).

- **To see it before you push:** `task security`, about 2 minutes. It scans the images as you last built them. The first run downloads Trivy, gitleaks and a list of vulnerabilities, which takes 1.9 GB in `.cache/trivy`.
- **If it fails for something you did not change,** a fix was published since the last run. In a Linux package, building again is enough, and CI always does. In a Python, npm or Go package, move the version in its lockfile, in a pull request of its own.
- **If there is a reason to wait,** add the finding to `.trivyignore.yaml` with that reason and the date it ends.
- **CodeQL** reads the code for unsafe patterns, and its findings are on the repository's Security page. A serious one that the pull request adds fails the job `security / code`. If it is wrong, dismiss it on its page with the reason, and run the job again ([ADR 0086](adr/0086-one-required-check.md)).

## What the layers don't say

These run inside the layers above, except the load tests, and answer questions a pass or fail of one function cannot.

- **Does the detector still judge as it did?** Its _behaviour tests_ replay real minutes recorded in a chaos campaign through a copy of the deployed models, and expect the recorded verdicts. The same normal minutes on a slightly slower machine must raise nothing, and with one service silent must alert ([ADR 0095](adr/0095-what-the-window-model-must-not-mind.md)). After retraining, run `task detector:copy-models`; a test fails until you do ([ADR 0044](adr/0044-model-behaviour-tests.md)).
- **Did a change make the models worse?** The _quality gate_ (`task ml:gate`, 40 seconds) trains them on a small real sample and compares their results with the recorded ones. CI runs it when `ml` is affected, and the full HDFS benchmark every Monday. If a lower result is meant, record it with `task ml:gate -- --record` and say why in the pull request ([ADR 0083](adr/0083-quality-gate-for-the-models.md)).
- **Does the detector compute what the models were trained on?** Its _parity tests_ feed the same lines to the detector and to `ml`'s training code, and compare every feature and verdict. The ONNX files are compared with the models they were exported from in the same way.
- **Does a rule hold for inputs nobody thought of?** _Property tests_ (Hypothesis) state the rule and generate the inputs: masking a log line twice changes nothing, any order of late lines gives the reference detector's verdicts. Locally each run tries new inputs; CI tries more, and the same ones every time.
- **How much can it take?** `task perf` measures the ingestion rate and the API's p95 latency on this laptop ([results](results/performance.md)). It needs `task down` first and is never run in CI, whose machines vary too much.
- **Would the tests notice a bug?** For each larger change we plant bugs in the code, one at a time, and see that a test fails for each. This is done by hand; the ADRs give the counts.

## Coverage

Each component must reach its language's floor by **its own** tests ([ADR 0080](adr/0080-coverage-floors.md)):

| Language   | Floor | Counted                              |
| ---------- | ----: | ------------------------------------ |
| Python     |  85 % | lines and branches together          |
| TypeScript |  80 % | lines, statements and branches, each |
| Go         |  80 % | statements                           |

Every component is well above its floor today. The floor is there to catch a component left without tests, and it is not a goal: don't write a test only to run a line. When `task test:cover -- <component>` lists lines you added, either test them or say in the pull request why not. What is left out on purpose today, with the reasons, is in ADR 0080.

A new Python package, npm workspace or Go module needs a gate too. A test fails until pyproject.toml's `[tool.coverage.run]` lists it, or its Vitest configuration writes the summary the gate reads.

## Writing a test

- **Name it after what must be true,** not after the function: `test_a_line_of_a_judged_trace_is_late_and_does_not_start_a_new_one`.
- **Put it in the component's `tests/` folder** (`*.test.ts` beside the code in the dashboard, `*_test.go` beside it in Go). Only its own component's coverage counts it.
- **Use the helpers that exist.** Each service has a module such as `correlator_testing.py`, imported by name; `ingestor_testing.py` has the Postgres and Redpanda containers.
- **Wait for a condition, never for a time:** `wait_until(lambda: ...)`, or `findByRole` in the dashboard.
- **Make a rare order of events happen every time.** The OpenTelemetry Collector's tests once failed only on a busy laptop, when the Collector looked at its folder after the first test file was there. Now that file is always there first.
- **In the dashboard, find elements as a user does,** by role and name, and fake the API at the network with MSW ([ADR 0071](adr/0071-dashboard-component-tests.md)).
- **See it fail once.** Break the code, watch the test go red, and put the code back. A test that ends before the wrong thing would have happened passes for the wrong reason.
- **Never use a real secret.** Make one at run time (`secrets.token_urlsafe`). Your `.env` cannot reach a Python test: the root `conftest.py` removes the stack's settings, so no test posts to your Discord channel or logs to your MLflow.

## When a test fails

- **Tests were skipped with "Docker is not running":** start Docker Desktop. In CI the same tests fail instead, so they cannot be forgotten.
- **It fails only in CI:** try CI's generated inputs with `HYPOTHESIS_PROFILE=ci`, and look for a time zone or a locale the test took from your machine.
- **An end-to-end test timed out:** its output ends with the state of every container and the last lines of the detector's and the correlator's logs. A failing browser test also leaves Playwright's trace, which CI keeps as an artifact.
- **The gates say "no report" or "none of its tests ran":** a component's tests did not run, which counts as a failure. Run `task test:cover -- <component>` and read what came before.
