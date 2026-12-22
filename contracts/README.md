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

## Change a contract

1. Edit `<topic>.schema.json` and its examples in `examples/<topic>/valid/` and `invalid/` (one file per way of breaking it; the file name says how).
2. `task contracts:generate`, then commit the schema, the examples and the generated code together.
3. A new field goes into `properties` but not `required` first; renaming or removing one is done in steps (ADR 0027).

## Commands

| Command                   | What it does                                                                                             |
| ------------------------- | -------------------------------------------------------------------------------------------------------- |
| `task contracts:generate` | Write the Python models and TypeScript types from the schemas                                            |
| `task lint:contracts`     | Fail if the generated code is older than the schemas, or `openapi.json` than the API's code (CI runs it) |
| `task api:openapi`        | Write `openapi.json` from platform-api's code                                                            |
| `npm test -w contracts`   | The TypeScript reader tests (also part of `task test`)                                                   |
