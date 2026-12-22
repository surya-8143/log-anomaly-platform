# 47. platform-api gets its own schema and a role that can only read the others

- **Status:** Accepted
- **Date:** 2026-12-22

## Context

Task 6.1 lists the tables the Platform API needs: users, services, logs (partitioned), templates, anomalies, incidents, incident_anomalies, chaos_runs, model_events.

Most of them already exist in platform-db. Each belongs to the service that writes it, and each service has its own Alembic history in its own schema:

| The plan's table              | Where it is                                                                                                              | Written by       |
| ----------------------------- | ------------------------------------------------------------------------------------------------------------------------ | ---------------- |
| logs (partitioned)            | `public.log_events`, one partition a day (ADR 0026, ADR 0028)                                                            | log-ingestor     |
| templates                     | `public.log_templates`                                                                                                   | log-ingestor     |
| anomalies                     | `detector.anomalies` and `detector.window_scores` (ADR 0036)                                                             | detector         |
| model_events                  | `detector.model_events` (ADR 0046)                                                                                       | detector         |
| incidents, incident_anomalies | `incidents.incidents`, `incidents.incident_anomalies`, `incidents.incident_events` (ADR 0041)                            | correlator       |
| chaos_runs                    | `chaos.faults`, `chaos.campaigns` (ADR 0030, ADR 0031)                                                                   | chaos-controller |
| services                      | no table: the services are the ones the detector scores, named in the log events, window scores, anomalies and incidents |                  |
| users                         | missing: the API's own logins (task 6.2)                                                                                 | platform-api     |

So the API mostly **reads** other services' tables, and writes only its users.

Every service so far logs in to platform-db as its owner, `platform`, which may create, change and drop anything. The API is different from the others: it faces the browser, and through the read-only demo account (task 6.2) it faces anyone with the link. A bug in it, or an SQL injection, would run with whatever rights its login has.

On 2026-12-22 the user chose: the API gets its own schema and its own Alembic history, and reads the other schemas through a read-only role. The detector writes `model_events` itself (ADR 0046).

## Decision

**The `api` schema.** platform-api's tables live in `api`, with Alembic's version table in `api.alembic_version`. Revision 0001 creates `api.users`: `username` (unique, 3 to 64 of `a-z 0-9 . _ -`, starting with a letter or digit), `password_hash`, `role` (`admin` or `viewer`, checked by the database) and `created_at`.

**The role `platform_api`**, the user in `DATABASE_URL`:

- `LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS`;
- a member of Postgres's built-in role `pg_read_all_data`: SELECT on every table in every schema, tables created later included, so no GRANT has to follow each new table;
- the owner of the schema `api` and of everything in it, and of nothing else. It writes only there: it cannot insert, update, delete, truncate, alter or drop anything in another schema, nor create a table in `public` or a new schema.

**`platform-api migrate`** gets two URLs:

1. As platform-db's owner (`ADMIN_DATABASE_URL`), in one transaction, it creates the role if it is missing, and sets its attributes and its password from `DATABASE_URL`. It sets them on every run, so a changed password takes effect, and attributes changed by hand are set back. (A role granted to it by hand stays: `migrate` does not revoke.) It grants `pg_read_all_data`, and creates the schema `api` owned by the role.
2. As the role (`DATABASE_URL`) it applies the migrations, so the tables they create belong to the role and not to the owner.

The settings refuse a `DATABASE_URL` with no password, or with a user that is not a plain role name (so it never needs quoting in SQL). `migrate`, which gets both URLs, also refuses a `DATABASE_URL` that logs in as the owner or names another database than `ADMIN_DATABASE_URL`. The password goes into SQL as a literal, never as text pasted into it, and no log line shows either password.

**The server checks with Postgres.** The serving container never gets the owner's URL (task 6.2 (c)), so it has nothing to compare against. At start, `platform-api serve` asks Postgres whether its login is a superuser or owns the database (`access.check_not_owner`), and refuses to run if so (exit code 2). This holds whatever the settings say. (Amended 2026-12-22: the first version compared the two URLs for every command, and the serving container in Compose failed that check; CI's first run of the image found it.)

**Run it** with `task api:migrate` (platform-db on 127.0.0.1:5434, from `task up PROFILES=pipeline`). The password is `PLATFORM_API_DB_PASSWORD` in `.env`, default `platform-api-local`. The API's container, and a migrate container in Compose, come with the API itself (tasks 6.2 and 6.3): the API server will get `DATABASE_URL` only, and the owner's password stays in the migrate container.

**Tested** against real Postgres 17 (`services/platform-api/tests/test_access.py`):

- the role reads every other service's table;
- 10 changes outside `api` (insert, update, delete, truncate, alter, drop, and creating a table or a schema) fail with SQLSTATE 42501 (permission denied, or "must be owner");
- it writes its own users;
- a table another service adds after the role exists is readable, and nothing more;
- its attributes;
- what it owns;
- a changed password;
- a password with quotes and `%` in it.

Granting the role `pg_write_all_data` fails 5 of those tests; making it a superuser fails 13.

## Consequences

- A bug in the API cannot change or remove another service's data, and cannot change its own rights.
- Each service keeps owning its tables and its migrations. Nothing in the other services changes, and they still log in as the owner.
- The API needs no change when another service adds a table: `pg_read_all_data` covers it. It also means the API reads every column of every table. Nothing in platform-db is secret from the API. The only secret it will hold, the password hashes, is its own.
- What the API has to remember goes in `api`, such as the demo account's chaos rate limit (task 6.3) if it needs a table.
- `pg_read_all_data` needs Postgres 14 or newer. platform-db runs 17. Since Postgres 15, ordinary roles cannot create tables in `public`; the tests check that this holds.
- `migrate` needs the owner's password. That is one more secret in the place that runs it, and none in the running API.

## Alternatives considered

- **One Alembic history for every table, as the plan's wording reads.** The other services already create and migrate their tables. Two histories would fight over the same tables, or the services would lose their own migrations.
- **The API logs in as the owner, like the other services.** This is the simplest, but the most exposed process would get the right to drop every table.
- **`GRANT SELECT` per schema, with `ALTER DEFAULT PRIVILEGES`.** This works, but every new schema needs another grant, and default privileges apply only to tables created by the role named in them. `pg_read_all_data` covers it all in one line.
- **Views in `api` over the other tables.** That is one more layer to keep in step with every migration of the other services, and they hide nothing that needs hiding.
- **Row-level security or column grants.** There is nothing in platform-db to hide from the API yet.
