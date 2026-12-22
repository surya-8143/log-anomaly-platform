# 48. The dashboard's accounts: argon2id passwords, an admin from .env, a demo with none

- **Status:** Accepted
- **Date:** 2026-12-22

## Context

Task 6.2 asks for sign-in to the dashboard:

- JWT access and refresh tokens, with argon2 password hashing (pwdlib);
- two roles, viewer and admin;
- the admin user seeded from the environment;
- a read-only demo viewer account for recruiters.

The accounts live in `api.users` (ADR 0047), which so far requires a password hash for every user.

On 2026-12-22 the user chose two things:

- **Tokens:** the access token (15 min) stays in the dashboard's memory and is sent as `Authorization: Bearer`. The refresh token is an httpOnly, SameSite=Strict cookie, replaced at each use and recorded in `api.refresh_tokens`.
- **The demo:** recruiters get in with a "Try the demo" button (`POST /auth/demo`), with no password to publish.

This ADR covers the accounts and their passwords, task 6.2 (a). The tokens and the HTTP API follow in 6.2 (b).

Constraints:

- The project's rule is that the user enters every password and secret themselves, never Claude.
- The API will run on a small free-tier VM (Phase 8) and on a 16 GB laptop.
- A sign-in should not tell an attacker which usernames exist.

## Decision

**Passwords** (`passwords.py`):

- They are stored as **argon2id** hashes from pwdlib's `Argon2Hasher` at its defaults. These are RFC 9106's second recommended option: 64 MiB of memory, 3 passes, 4 lanes, and a random 16-byte salt per hash. One check takes about 70 ms on the laptop.
- The hash text carries its settings, so a hash made with weaker ones is replaced at the next correct sign-in (`verify_and_update`).
- Input longer than 1024 characters is refused before hashing.

**Signing in** (`users.authenticate`):

- A username matches in any case and with spaces around it: usernames are lower case, as the database checks.
- A wrong password, an unknown user and the demo account all cost exactly one argon2 check. The last two are checked against a hash of a password nobody has. All three failures look the same and take as long.

**The admin account** comes from `.env`, where the user types it: `API_ADMIN_USERNAME` (default `admin`) and `API_ADMIN_PASSWORD`, at least 12 characters.

- `platform-api migrate` runs as the API's role. After the migrations, it creates the account, or makes it match again: role admin, this password.
- A password that still matches keeps its hash, so a restart rewrites nothing. A new password replaces the old one.
- A viewer with that name becomes the admin.
- With no password set, no admin account is created, and `migrate` logs a warning that says which setting to fill in.
- The admin password is needed only where `migrate` runs. The running API never gets it.

**The demo account** is migration 0002:

- `password_hash` may now be empty, and a check constraint lets only a viewer have no password.
- The row `demo` is that viewer. A user who was already named `demo` becomes it.
- It can never sign in with a password: `authenticate` refuses it like a wrong password. Only `POST /auth/demo`, in 6.2 (b), will issue its tokens. `demo` can never be the admin; the settings refuse that name.

**No value in an error.** The settings use pydantic's `hide_input_in_errors`. `platform-api migrate` logs only each error's setting and message, so a too-short password is reported without being shown. The tests check both.

**See the accounts** with `task api:users`: username, role, whether a password is set, and when the account was created. It never shows a hash.

## Consequences

- A copy of `api.users` gives an attacker only salted argon2id hashes, each costing 64 MiB and about 70 ms to try.
- Changing the admin password means editing `.env` and running `migrate` again. The tokens issued before the change are handled in 6.2 (b).
- Each sign-in briefly takes 64 MiB. A burst of sign-ins could press a small container. Rate limiting (task 6.5) caps that, and the API's memory limit must allow a few at once.
- Only the admin comes from `.env`. Other accounts would need an admin endpoint, which nothing asks for yet.
- Usernames are lower case only: "Ada" and "ada" are one account.

## Alternatives considered

- **bcrypt.** It is older and needs little memory, so GPUs crack it faster. It also takes no more than 72 bytes of a password. The plan names argon2.
- **scrypt or PBKDF2 from the standard library.** That would mean no new package, but parameters chosen by hand, and no "upgrade on sign-in" for free.
- **An admin endpoint or CLI command to create users.** It is more than the plan needs. The admin from `.env` is the one account the user manages.
- **A demo account with a published password.** It is simpler, but the "password" would be public anyway, and recruiters would have to type it. The user chose the button.
- **No demo row: a token for a made-up user.** Tokens and refresh tokens then would not point at a real row. With the row, every token belongs to a user in `api.users`.
