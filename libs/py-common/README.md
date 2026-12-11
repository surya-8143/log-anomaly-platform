# py-common

Shared Python code used by the platform services (`import py_common`).

It will hold the settings loader, structured logging setup, Kafka client wrapper and the pydantic models generated from `contracts/`. Each piece arrives with the phase that first needs it.
