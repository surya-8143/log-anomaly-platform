"""A planted mistake (task 9.6): it must fail the job `code`. Removed in the next commit."""

import logging
import os


def sign_in() -> None:
    password = os.environ["SHOP_PASSWORD"]
    logging.getLogger(__name__).warning("signing in with the password %s", password)
