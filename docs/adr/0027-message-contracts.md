# 27. Message contracts: JSON Schema first, code generated for Python and TypeScript

- **Status:** Accepted
- **Date:** 2026-12-16

## Context

Until task 4.4, the shape of a `logs.parsed` message existed only as Python code inside log-ingestor (ADR 0026). Its readers come later, in other services and languages:

| Topic         | Written by             | Read by                                                       |
| ------------- | ---------------------- | ------------------------------------------------------------- |
| `logs.parsed` | log-ingestor (Python)  | the detector (Python, Phase 5)                                |
| `anomalies`   | the detector (Phase 5) | the incident correlator and the API (Python)                  |
| `events.live` | Phase 5                | the API's WebSocket, then the dashboard (TypeScript, Phase 7) |

Two services that keep the shape in their own code drift apart silently, and the mismatch shows only at run time: a field renamed on one side, a number one language cannot hold, a `null` the other side did not expect. Services are also started and updated one at a time (Compose now, Kubernetes in Phase 10), so for a while a new writer meets old readers and the other way round.

A concrete case, found while writing this contract: `logs.parsed` carried `time_unix_nano`, about 1.8 × 10¹⁸. JavaScript numbers are exact only up to 2⁵³ (about 9 × 10¹⁵), so a TypeScript reader would have read a slightly different time without any error.

## Decision

**Each topic's message is described once, as a JSON Schema (draft 2020-12) in `contracts/<topic>.schema.json`. Python and TypeScript code is generated from it, and tests on both sides check real messages and shared examples against it.**

### What is in `contracts/`

- `logs.parsed.schema.json`: the contract. Its `title` (`ParsedLogEvent`) names the generated types; descriptions become their doc comments.
- `examples/logs.parsed/valid/*.json` and `invalid/*.json`: example messages, shared by both languages' tests.
  - The valid ones are real lines from the running shop, plus a line that was not JSON and one with a field the contract does not name.
  - Each invalid one is a real message broken in one way; its file name says how (`template-id-as-text.json`).
- `generate.py`: writes the generated code (`task contracts:generate`), or checks it is up to date (`task lint` runs `task lint:contracts`).
- `ts/`: the generated TypeScript types, and `test/`: the TypeScript reader tests. `contracts` is an npm workspace, so the dashboard can import its types later.

The generated code is committed:

| Language   | Generator                      | Output                                                          |
| ---------- | ------------------------------ | --------------------------------------------------------------- |
| Python     | datamodel-code-generator 0.112 | Pydantic v2 models in `libs/py-common/src/py_common/contracts/` |
| TypeScript | json-schema-to-typescript 16   | interfaces in `contracts/ts/`                                   |

Both generators are dev tools only, not in any image. Their output is formatted with the repo's ruff and Prettier, so `task format` never changes it.

### Rules in the schemas

- **Every field is required; "no value" is `null`.** A reader never has to guess whether a missing field and a `null` mean the same thing. (`trace_id: null` is valid; no `trace_id` is not.)
- **Readers ignore fields they do not know; writers send only fields the schema names.** The schema leaves objects open (no `additionalProperties: false`), and the generated Pydantic models ignore extra fields. A writer can then start sending a new field before every reader knows it. The writer-side tests make sure a writer never sends a field the schema does not list.
- **No numbers a JavaScript reader would change.** Integers beyond 2⁵³ go as strings, or not at all. `time_unix_nano` was dropped; `time` (RFC 3339, to the microsecond) carries the time.
- **`format` is checked.** In JSON Schema 2020-12, `format: date-time` is only a note unless the validator is told to check it. ajv checks it with ajv-formats; the Python tests use a date-time check of their own, because jsonschema needs an extra package for it.

### How readers and writers use it

- **Python readers:** `ParsedLogEvent.model_validate_json(value, strict=True)`. With `strict`, `"7"` is not an integer and a number is not a date, just as in the schema.
- **TypeScript readers:** ajv (draft 2020-12, `strict`, ajv-formats). Its validator narrows an `unknown` message to the generated `ParsedLogEvent` type.
- **Python writers** build their messages with the generated model; log-ingestor does.
  - Building the message checks it.
  - An event the model refuses is a bug in log-ingestor: the event is stored, but not sent on. It is logged as `event not passed on` and counted in `ingestor_contract_violations_total`. One line must not stop the pipeline.

### Contract tests

- **Reader side**, the same examples in both languages:
  - Python: `libs/py-common/tests/test_contracts.py`. TypeScript: `contracts/test/contracts.test.ts`.
  - Each schema is valid JSON Schema, and ajv compiles it in strict mode.
  - Each topic has valid and invalid examples.
  - Every valid example is accepted, both by the schema and by the generated Python model or ajv; every invalid one is refused by both.
  - What the Python model writes keeps the schema, and an unknown field is ignored.
  - In TypeScript, reader code that uses the generated type must compile.
- **Writer side** (`services/log-ingestor/tests/test_contract.py`):
  - A real batch, and random input from Hypothesis (any text, NUL, broken UTF-16, NaN, nested fields, bad IDs), go through the ingestor.
  - Every message it sends must keep the schema, checked with jsonschema on the schema file, not with the generated model, so a wrong model cannot hide a wrong message.
  - It must send no undeclared field, and hold back no event.

Breaking things on purpose showed what catches what:

- Schema changed but code not regenerated: `task lint` fails ("out of date"), and so does the example test.
- Ingestor's cleaning of trace IDs broken: Hypothesis found a failing input in 3 s.
- A field renamed in the schema: `tsc` fails in the TypeScript reader, mypy fails in log-ingestor, and 12 Python tests fail.

On the running stack (`task up PROFILES=shop,pipeline`, 2026-12-16), all 348 messages written to `logs.parsed` in 90 seconds kept the schema and were read by the strict model, with no undeclared field; `ingestor_contract_violations_total` stayed at 0.

### Changing a contract

1. Edit the schema and the examples, then run `task contracts:generate`.
2. **Adding a field** is safe, in this order:
   - add it to `properties`, but not to `required`;
   - writers start sending it; readers ignore it until they use it;
   - once every message still kept in the topic has it (`logs.parsed` keeps one day), it can become required.
3. **Renaming, removing or retyping a field** breaks readers. Do it as add, then switch, then remove:
   - add the new field;
   - move writers, then readers, to it;
   - remove the old field in a later change.

## Consequences

- One file to read, review and change per topic. A change to a message shows up as a schema diff in the pull request, together with the regenerated code and examples.
- Python and TypeScript readers get types that cannot drift from what writers send. CI fails if they do (`task lint`, the contract tests).
- `logs.parsed` lost `time_unix_nano`. It had no reader yet, so nothing else changed.
- A new contract needs a schema, valid and invalid examples (the tests require both), and `task contracts:generate`. The tests then pick it up by themselves.
- Two more dev tools to keep up to date: datamodel-code-generator (with black and isort, about 6 MB) and json-schema-to-typescript (about 5 MB).
- Nothing enforces the contract inside Redpanda: a program that skips the generated code could still write anything. The writer tests are the guard.

## Alternatives considered

- **Pydantic models as the source, JSON Schema exported from them:** Python would come first and TypeScript second. A change to a message would hide in Python code instead of showing as a schema change.
- **Avro or Protobuf with a schema registry** (Redpanda has one built in): compact binary messages, and the broker can refuse incompatible changes. But every reader and writer would need the registry and a decoder. Messages would no longer be readable JSON in Console and in tests. And the dashboard receives JSON over a WebSocket anyway. Redpanda's registry also accepts JSON Schema, so these same schemas could be registered there later.
- **Types written by hand in each language, plus tests:** they drift. The tests would only check what someone remembered to test.
- **AsyncAPI:** it describes topics, keys and servers as well as messages. That is more than is needed for four topics, and its message part can point at these JSON Schemas later.
- **Closed objects (`additionalProperties: false`):** a writer that adds a field would break every reader not yet updated. Readers that ignore unknown fields, plus writers that are tested, give the same safety without that.
