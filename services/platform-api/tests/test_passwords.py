"""Passwords are stored as argon2id hashes with RFC 9106's settings, and a check takes as
long when there is no hash to check against."""

import threading
import time
from unittest.mock import patch

import pytest
from pwdlib import PasswordHash
from pwdlib.hashers.argon2 import Argon2Hasher

from platform_api import passwords

PASSWORD = "correct horse battery"


def test_a_hash_is_argon2id_with_its_settings_and_never_the_password() -> None:
    hashed = passwords.hash_password(PASSWORD)

    assert hashed.startswith("$argon2id$v=19$m=65536,t=3,p=4$")
    assert PASSWORD not in hashed
    assert passwords.hash_password(PASSWORD) != hashed  # a new salt each time


def test_only_the_right_password_matches() -> None:
    hashed = passwords.hash_password(PASSWORD)

    assert passwords.check(PASSWORD, hashed) == (True, None)
    assert passwords.check("correct horse batterY", hashed) == (False, None)
    assert passwords.check("", hashed) == (False, None)


def test_a_hash_made_with_weaker_settings_is_replaced_at_the_next_correct_check() -> None:
    weak = PasswordHash((Argon2Hasher(time_cost=1, memory_cost=1024, parallelism=1),))
    hashed = weak.hash(PASSWORD)

    valid, new_hash = passwords.check(PASSWORD, hashed)

    assert valid
    assert new_hash is not None
    assert new_hash.startswith("$argon2id$v=19$m=65536,t=3,p=4$")
    assert passwords.check("wrong", hashed) == (False, None)  # never for a wrong one


def test_no_hash_or_an_unknown_one_matches_nothing_and_still_costs_a_check() -> None:
    with patch.object(passwords._hasher, "verify", wraps=passwords._hasher.verify) as verify:
        assert passwords.check(PASSWORD, None) == (False, None)
        assert passwords.check(PASSWORD, "not a hash") == (False, None)

    assert verify.call_count == 2


def test_at_most_two_checks_run_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    running, most = 0, 0
    lock = threading.Lock()

    def slow_check(password: str, password_hash: str) -> tuple[bool, None]:
        nonlocal running, most
        with lock:
            running += 1
            most = max(most, running)
        time.sleep(0.05)
        with lock:
            running -= 1
        return False, None

    monkeypatch.setattr(passwords._hasher, "verify_and_update", slow_check)
    threads = [
        threading.Thread(target=passwords.check, args=(PASSWORD, "$argon2id$...")) for _ in range(8)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert most == passwords.AT_ONCE == 2
