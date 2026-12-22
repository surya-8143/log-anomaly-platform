"""Passwords (ADR 0048): stored as argon2id hashes, never as themselves.

pwdlib's argon2 settings are RFC 9106's second recommended option: 64 MiB of memory,
3 passes, 4 lanes, a random 16-byte salt per hash. One check takes about 70 ms on the
laptop. The hash text carries its settings (`$argon2id$v=19$m=65536,t=3,p=4$...`), so a
hash made with weaker ones is recognised and replaced at the next correct sign-in.
"""

from functools import cache

from pwdlib import PasswordHash
from pwdlib.exceptions import UnknownHashError
from pwdlib.hashers.argon2 import Argon2Hasher

# What an admin password from .env must have at least. Sign-in takes any length up to
# MAX_LENGTH, so the check never tells what the rule is.
MIN_LENGTH = 12
# Longer input is refused before hashing: argon2 takes any length, but nobody types more.
MAX_LENGTH = 1024

_hasher = PasswordHash((Argon2Hasher(),))


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def check(password: str, password_hash: str | None) -> tuple[bool, str | None]:
    """Whether `password` matches `password_hash`, and a new hash to store in its place
    when the stored one was made with weaker settings (else None).

    No hash (an unknown user, or the demo account) still costs one argon2 check, on a
    hash of a password nobody has, so the time a sign-in takes does not tell which
    usernames exist.
    """
    if password_hash is None:
        _hasher.verify(password, _nobodys_hash())
        return False, None
    try:
        return _hasher.verify_and_update(password, password_hash)
    except UnknownHashError:  # not a hash pwdlib knows: nothing matches it
        _hasher.verify(password, _nobodys_hash())
        return False, None


@cache
def _nobodys_hash() -> str:
    return _hasher.hash("a password nobody has")
