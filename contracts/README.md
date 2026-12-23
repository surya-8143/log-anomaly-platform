# contracts

The shapes of the platform's messages, one JSON Schema per Kafka topic: the source of truth (ADR 0027). Code for each language is generated from them; never edit the generated files.

| Topic         | Schema                                                               | Python (`py_common.contracts`) | TypeScript (`contracts/ts`) |
| ------------- | -------------------------------------------------------------------- | ------------------------------ | --------------------------- |
| `logs.parsed` | [logs.parsed.schema.json](logs.parsed.schema.json)                   | `ParsedLogEvent`               | `ParsedLogEvent`            |
| `logs.parsed` | [logs.parsed.progress.schema.json](logs.parsed.progress.schema.json) | `IngestProgress`               | `IngestProgress`            |
| `anomalies`   | [anomalies.schema.json](anomalies.schema.json)                       | `Anomaly`                      | `Anomaly`                   |
| `anomalies`   | [anomalies.progress.schema.json](anomalies.progress.schema.json)     | `DetectorProgress`             | `DetectorProgress`          |
| `events.live` | [events.live.schema.json](events.live.schema.json)                   | `IncidentEvent`                | `IncidentEvent`             |

The HTTP API's contract is [openapi.json](openapi.json), platform-api's OpenAPI document (ADR 0060). It goes the other way: generated from the API's code (`task api:openapi`), never edited by hand. The dashboard's typed client is generated from it (Phase 7).

A change to it must not break the API's clients (ADR 0079): `task api:breaking` compares it with `origin/main` (CI: with the pull request's base) using oasdiff. To remove a route or a field, deprecate it first, with a sunset date at least 7 days ahead, and remove it on or after that date:

```python
@router.get("/api/old", deprecated=True, openapi_extra={"x-sunset": "2027-01-31"})
colour: str = Field(deprecated=True, json_schema_extra={"x-sunset": "2027-01-31"})
```

A break accepted as it is gets a line in [openapi-accepted.md](openapi-accepted.md), added by the pull request that makes it: the date, the method and the path, the change in the report's words, and why. For example:

```markdown
- 2027-01-04 GET /api/things removed the required property `colour` from the response with the `200` status (#120: no client reads it)
```

## Read a message

Python:

```python
from py_common.contracts import ParsedLogEvent

# Raises pydantic.ValidationError if the message breaks the contract.
event = ParsedLogEvent.model_validate_json(value, strict=True)
```

TypeScript:

```ts
import { Ajv2020 } from "ajv/dist/2020.js";
import addFormats from "ajv-formats";
import type { ParsedLogEvent } from "contracts";
import schema from "contracts/logs.parsed.schema.json" with { type: "json" };

const ajv = new Ajv2020({ strict: true });
addFormats(ajv);
const isParsedLogEvent = ajv.compile<ParsedLogEvent>(schema);
```

Readers ignore fields they do not know: a writer may add one before every reader is updated.

`logs.parsed` carries two kinds of message: log lines, and log-ingestor's progress markers (ADR 0039), which have the Kafka header `kind: progress`. `anomalies` does too: anomalies, and the detector's progress markers (ADR 0040). A schema file is named after its topic; `logs.parsed.progress` and `anomalies.progress` are the markers' (not topics of their own). In Python, `py_common.progress.is_progress(message.headers())` tells them apart.

## Who writes and who reads

[parties.json](parties.json) says, for each message, who sends it and who reads it (ADR 0078). Each of these parties has a contract test that reads the table, and `libs/py-common/tests/test_parties.py` checks the table against the services' code.

| Message                | Writers      | Readers                  | Live feed frame |
| ---------------------- | ------------ | ------------------------ | --------------- |
| `logs.parsed`          | log-ingestor | detector, platform-api   | `log`           |
| `logs.parsed.progress` | log-ingestor | detector                 | none            |
| `anomalies`            | detector     | correlator, platform-api | `anomaly`       |
| `anomalies.progress`   | detector     | correlator, platform-api | `judged`        |
| `events.live`          | correlator   | platform-api             | `incident`      |

platform-api sends each framed message on to the dashboard (`/api/ws/live`), which reads the frames.

Each party's test is `services/<party>/tests/test_contract.py` (`dashboard/src/live/contract.test.ts` for the dashboard), and it starts with `PARTY = "<party>"`:

- **A reader** must read every valid example of what it reads, through its own step from a Kafka message to what it uses, and get what the example says. It must skip every invalid one and count it, and skip the topic's other messages.
- **A writer's** real messages must keep the schema, with the table's topic and headers, and name no field the schema does not.

To add a reader or a writer:

1. Add the party to the message's row in `parties.json`.
2. Write its `test_contract.py` like the others: `to_read`, `to_refuse` and `to_skip` give a reader's cases, and `Producer` and `check_written` check a writer (helpers in `libs/py-common/tests/contracts_testing.py`).
3. `task test:contract`. `test_parties.py` fails until the code, the table and the test agree.

## Change a contract

1. Edit `<topic>.schema.json` and its examples in `examples/<topic>/valid/` and `invalid/` (one file per way of breaking it; the file name says how). Every reader's contract test reads the new examples.
2. `task contracts:generate`, then commit the schema, the examples and the generated code together.
3. A new field goes into `properties` but not `required` first; renaming or removing one is done in steps (ADR 0027).

## Commands

| Command                   | What it does                                                                                              |
| ------------------------- | --------------------------------------------------------------------------------------------------------- |
| `task contracts:generate` | Write the Python models and TypeScript types from the schemas                                             |
| `task lint:contracts`     | Fail if the generated code is older than the schemas, or `openapi.json` than the API's code (CI runs it)  |
| `task api:openapi`        | Write `openapi.json` from platform-api's code                                                             |
| `task api:breaking`       | Fail if `openapi.json` breaks the API's clients, compared with `origin/main` (oasdiff in Docker)          |
| `npm test -w contracts`   | The TypeScript reader tests (also part of `task test`)                                                    |
| `task test:contract`      | Every contract test: the schemas and examples, each party's test, the table and the OpenAPI check's rules |
