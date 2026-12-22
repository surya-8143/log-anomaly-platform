"""Passwords (ADR 0048): stored as argon2id hashes, never as themselves.

pwdlib's argon2 settings are RFC 9106's second recommended option: 64 MiB of memory,
3 passes, 4 lanes, a random 16-byte salt per hash. One check takes about 70 ms on the
laptop. The hash text carries its settings (`$argon2id$v=19$m=65536,t=3,p=4$...`), so a
hash made with weaker ones is recognised and replaced at the next correct sign-in.

At most `AT_ONCE` hashes are computed at a time; the others wait. uvicorn runs up to 40
requests in threads, and 40 sign-ins at 64 MiB each would need 2.5 GB.
"""

from functools import cache
from threading import BoundedSemaphore

from pwdlib import PasswordHash
from pwdlib.exceptions import UnknownHashError
from pwdlib.hashers.argon2 import Argon2Hasher

# What an admin password from .env must have at least. Sign-in takes any length up to
# MAX_LENGTH, so the check never tells what the rule is.
MIN_LENGTH = 12
# Longer input is refused before hashing: argon2 takes any length, but nobody types more.
MAX_LENGTH = 1024

AT_ONCE = 2

_hasher = PasswordHash((Argon2Hasher(),))
_slots = BoundedSemaphore(AT_ONCE)


def hash_password(password: str) -> str:
    with _slots:
        return _hasher.hash(password)


def check(password: str, password_hash: str | None) -> tuple[bool, str | None]:
    """Whether `password` matches `password_hash`, and a new hash to store in its place
    when the stored one was made with weaker settings (else None).

    No hash (an unknown user, or the demo account) still costs one argon2 check, on a
    hash of a password nobody has, so the time a sign-in takes does not tell which
    usernames exist.
    """
    if password_hash is None:
        return _matches_nothing(password)
    try:
        with _slots:
            return _hasher.verify_and_update(password, password_hash)
    except UnknownHashError:  # not a hash pwdlib knows: nothing matches it
        return _matches_nothing(password)


def _matches_nothing(password: str) -> tuple[bool, None]:
    nobodys = _nobodys_hash()
    with _slots:
        _hasher.verify(password, nobodys)
    return False, None


@cache
def _nobodys_hash() -> str:
    return hash_password("a password nobody has")
