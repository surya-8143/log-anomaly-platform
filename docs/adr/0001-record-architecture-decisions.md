# 1. Record architecture decisions

- **Status:** Accepted
- **Date:** 2026-12-12

## Context

This project makes many design choices (streaming platform, log parser, model serving format, deployment target). Months later it is easy to forget _why_ a choice was made, and in an interview "why did you pick X?" matters as much as "what is X?".

## Decision

We record every significant architecture decision as an **Architecture Decision Record (ADR)**, in the format described by Michael Nygard in [Documenting Architecture Decisions](https://cognitect.com/blog/2011/11/15/documenting-architecture-decisions).

- ADRs live in `docs/adr/`, named `NNNN-short-title.md` and numbered in order.
- Each one has: **Status**, **Context** (the forces at play), **Decision**, **Consequences** (good and bad), and the **Alternatives considered**.
- New ADRs start from [template.md](template.md).
- An ADR is never deleted. When a decision changes, a new ADR supersedes the old one, and the old one's status becomes `Superseded by NNNN`.

A decision is "significant" if it is hard to reverse, affects more than one component, or picks one tool over a well-known alternative.

## Consequences

- The reasoning behind the project is written down and reviewable in PRs.
- The ADRs double as interview preparation.
- Writing an ADR takes a few minutes per decision.

## Alternatives considered

- **No written record:** fastest, but the reasoning is lost.
- **A wiki or a single design doc:** lives apart from the code and drifts out of date; ADRs are versioned with the code they describe.
