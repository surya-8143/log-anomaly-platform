# py-common

Shared Python code used by the platform services (`import py_common`).

- `py_common.logs`: the shared JSON log line (ADR 0014). Call `configure_logging(service, level)` once at startup, then log with `get_logger().info("fixed text", field=value)`.

Still to come, each with the phase that first needs it: the Kafka client wrapper and the pydantic models generated from `contracts/`.
