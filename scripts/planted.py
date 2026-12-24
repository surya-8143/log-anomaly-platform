"""Planted, to see CodeQL fail a pull request. Removed by the next commit."""

import getpass
import logging


def sign_in() -> None:
    password = getpass.getpass()
    logging.getLogger(__name__).warning("signing in with %s", password)
