# 2. One monorepo, one command runner, per-language workspaces

- **Status:** Accepted
- **Date:** 2026-12-12

## Context

The platform has about ten components in three languages: Python (ML, ingestor, detector, API, orders, chaos controller), TypeScript (storefront, dashboard, e2e tests) and Go (payments). They share message contracts (`contracts/`), the log-parsing code (`logad.parsing` is used by both `ml/` and the ingestor) and one CI pipeline. Development happens on a Windows laptop, but CI and containers run Linux.

## Decision

1. **One git repository (monorepo)** for every component, the ML code, deployment and docs.
2. **Each language uses its own native workspace tool:**
   - **uv workspace** for Python. The root `pyproject.toml` is a _virtual_ root (no code); members are `libs/*`, the Python services and later `ml`. One `uv.lock` and one `.venv`.
   - **npm workspaces** for Node. One `package-lock.json`.
   - **`go.work`** for Go. Each Go service is its own module.
3. **Task (`Taskfile.yml`)** is the single entry point (`task setup`, `task lint`, `task test`, `task up`, `task down`). CI calls the same tasks, so "passes locally" means "passes in CI".
4. **Shared lint config at the root:** ruff, mypy (strict) and pytest in `pyproject.toml`; ESLint (flat config) and Prettier; golangci-lint v2.
5. **pre-commit** runs basic file checks, ruff, Prettier and gitleaks on every commit. ruff and Prettier run as _local_ hooks from the locked versions in `uv.lock` / `package-lock.json`, so the hook, `task lint` and CI can never disagree about a version.

## Consequences

- One PR can change a contract and every producer and consumer of it, with one CI run proving they still agree.
- Shared code (`py-common`, `logad.parsing`) is imported directly, with no publishing step. (Since ADR 0025 the parser is the library `libs/log-templates`.)
- The Taskfile discovers Python projects (folders with a `pyproject.toml`) and Go modules (folders with a `go.mod`), so a new service is linted and tested without editing the Taskfile.
- mypy runs once per Python project, because two projects may each have a `tests/test_config.py`, which would clash in a single run. pytest avoids the same clash with `--import-mode=importlib`.
- CI has to use path filters (Phase 9) so a dashboard change does not rebuild every image.
- Task runs commands with its own built-in POSIX shell, which on Windows gives paths with backslashes. The Taskfile converts them with `toSlash`.
- **TypeScript is pinned to 6.0.x:** TypeScript 7 (the Go-based compiler) is out, but typescript-eslint 8 supports only TypeScript below 6.1. Revisit when typescript-eslint supports 7.

## Alternatives considered

- **One repo per service (polyrepo):** clearer ownership, but contract changes need coordinated PRs across repos, and the project is built by one person.
- **Make instead of Task:** Make is not installed on Windows by default and its syntax depends on the shell. Task is a single binary with YAML config that behaves the same everywhere.
- **Nx, Turborepo, Bazel or Pants:** strong multi-language build systems, but heavy to learn and configure for a project of this size; the native workspace tools plus Task cover what is needed.
- **Poetry or pip-tools instead of uv:** uv is much faster, manages Python versions itself, and has first-class workspaces.
- **Remote pre-commit hooks for ruff and Prettier:** simpler config, but they pin a second copy of each tool's version, which drifts from the lockfiles.
