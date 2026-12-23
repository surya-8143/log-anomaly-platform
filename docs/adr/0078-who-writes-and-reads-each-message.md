# 78. Who writes and who reads each message: one table, a contract test for each

- **Status:** Accepted
- **Date:** 2026-12-24

## Context

Each Kafka message has a JSON Schema in `contracts/`, with valid and invalid examples ([ADR 0027](0027-message-contracts.md)). Before this task, the tests checked:

- **The generated models.** py-common's tests read every example with its Pydantic model, and the `contracts` package reads them with ajv. That shows the model can read every valid example. It does not show that a service's own reading code does.
- **Some writers.** log-ingestor's lines, the detector's anomalies and the correlator's events were checked against the schema files with jsonschema.

Reading the services' code for task 8.3 found these gaps:

- **Readers.** The bugs live in each service's own step from a Kafka message to what it uses: which headers it looks at, whether it parses strictly, whether it skips and counts what breaks the contract. That step was tested with made-up messages, not with the shared examples:
  - the correlator never read an example;
  - platform-api read a few;
  - the detector read the valid log lines through `from_event`, past its Kafka step.
- **Writers.** The detector's progress marker was checked only by parsing it with its own model, not against the schema. log-ingestor's marker was checked, but in its loop's tests, not with its lines.
- **The live feed.** platform-api sends each message on to the dashboard as a frame, `{"type": ..., "data": ...}`. Nothing checked that a frame's data keeps the contract. The dashboard's page tests pushed no frames at all, and its socket tests used partial data.
- **Nothing listed who reads what.** A new reader would get no contract test, and nothing would notice.

## Decision

**One table, `contracts/parties.json`, says who writes and who reads each message.** For each schema it gives:

- its topic;
- the headers that tell it apart from the topic's other messages (`kind: progress` for markers);
- its writers and its readers, called parties: a folder of `services/`, or the dashboard;
- its frame on the live feed, or null for a message that never leaves Kafka.

**Each party has a contract test driven by the table:** `services/<party>/tests/test_contract.py`, or `dashboard/src/live/contract.test.ts`. Each one names its party (`PARTY = "detector"`). The shared helpers in `contracts_testing.py` turn the table and the examples into the test's cases.

- **A reader** is tested through the service's own Kafka step: the detector's `judge`, the correlator's `correlate`, platform-api's `feed.read`. It gets real `confluent_kafka.Message` objects with the writer's headers, and a core that records what it is given. A reader must:
  - give the core exactly what each valid example says;
  - skip every invalid example and count it in its metric;
  - skip the topic's other messages (`to_skip`): platform-api skips log-ingestor's markers.
- **A writer** is tested through its own producing code (`publish`, `send_progress`, the `Publisher`, log-ingestor's loop) with a producer that records what it is given (`contracts_testing.Producer`). Its messages must:
  - keep the schema file, checked with jsonschema;
  - name no field the schema does not;
  - carry the table's headers;
  - go to the table's topic, which is also the default in the service's settings.

  Each test's `WRITTEN` must name exactly the schemas the table says it writes.

- **The live feed:**
  - **platform-api.** Each valid example's frame must have the table's type. Its data must keep the schema, name no extra field, and be the same message.
  - **The dashboard.** Its `LiveFeed` must pass each framed example to the page unchanged. The times the pages work out from it (`instant`, `liveSignOf`, `later`) must not be NaN. Live Logs must draw every valid line, the one with no severity too.

**The table is checked against the code** (`libs/py-common/tests/test_parties.py`). It reads every service's source with Python's `ast` module, without running it:

- Code that builds a contract's model (`Model(...)`, `Model.model_validate(...)`) writes that message.
- Code that parses one from bytes (`Model.model_validate_json(...)`, as ADR 0027 asks readers to) reads it.

These must be exactly the table's Python rows. The test also checks:

- each party has its contract test, naming it;
- every topic in the table is created by `deploy/redpanda/create-topics.sh`;
- the messages of one topic differ by their headers;
- every message has a writer and a reader.

The tests are marked `contract`, and `task test:contract` runs them alone, with the `contracts` package's and the dashboard's: 314 tests in about 26 s, with no Docker. `task test` still runs them all, as before.

15 planted bugs were each caught, such as:

- a reader parsing without `strict`;
- a marker sent without its header;
- frames or events with their nulls left out;
- the dashboard dropping `judged` frames;
- Live Logs breaking on a line with no severity;
- a new reader in chaos-controller;
- a reader missing from the table.

One bug was caught only after a fix. The correlator's events had all been sent after their incident resolved, so `resolved_at`, the one field that can be null, never was. The test now sends events while the incident is open too.

## Consequences

- **What fails, and when.**
  - A new reader or writer fails `test_parties.py` until the table names it.
  - The table names a party only if that party has a contract test.
  - That test reads the table, so every example of what the party reads is tested at once.
  - A new example is read by every reader of its message with no test change.
- **Adding a message** is a schema, its examples, a row in the table, and a reader and a writer passing their tests.
- **A later kind of message** on a topic (ADR 0055) gets its own row and header. Every reader of that topic must then skip it.
  - platform-api already skips a `kind` it does not know.
  - The detector and the correlator look only for `kind: progress`. They would try to read such a message as a line or an anomaly, and skip it only because it breaks that contract.
  - Their `to_skip` cases will test this once the message exists.
- **What the scan can see.**
  - It sees only what goes through a contract's model. A service that read a message with `json.loads` and dict lookups would be invisible to it, but ADR 0027 already rules that out.
  - It counts building a model as writing. A service that built one for another reason would have to be named as a writer, or the scan changed.
  - It reads Python only. The dashboard's row, a reader of frames, is kept by hand: its contract test fails if `frames.readers` does not name it.
- **A party test is more than a model test.** It goes through the service's own Kafka step and its metrics. A change to `judge`, `correlate` or `feed.read` may need its contract test changed with it.
- **The dashboard loads the table and the examples with Vite's `import.meta.glob`** (`src/test/contracts.ts`), because its tests run with the browser's types and cannot use Node's file APIs.

## Alternatives considered

- **Pact (consumer-driven contracts).** Each reader writes down what it expects, and each writer is checked against those expectations through a broker. It is built for teams that release apart, and its message support needs a Pact file per pair and a broker or shared folder. Here the schemas are already the agreement, in one repository, so one table and the examples do the same job with nothing to run.
- **Only the model tests (what py-common had).** They show the model can read the examples, but not that a service's reader uses it strictly, looks at the right header, or skips and counts what breaks. None of the bugs planted here would fail them: they never run a service's code.
- **A test per reader, written by hand, without a table.** That is what existed. Nothing tells you a reader is missing one, and a new example has to be added to each test.
- **Listing readers and writers in the schema files** (an `x-readers` keyword). The schemas would then change whenever a service does, and the generated code would be rewritten each time. A separate table keeps the schemas about shapes only.
