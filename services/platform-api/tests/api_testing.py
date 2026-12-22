"""Test helpers for platform-api: the API's role and the URL it logs in with.

Imported by name from the tests (the root pyproject adds this folder to pytest's path).
"""

import secrets

from sqlalchemy import make_url

ROLE = "platform_api"
PASSWORD = "platform-api-test"
# The app's: the token signing secret, and the admin account the `client` fixture makes.
JWT_SECRET = secrets.token_urlsafe(48)  # a new one each test run
ADMIN = "admin"
ADMIN_PASSWORD = "the admin test password"


def as_role(url: str, password: str = PASSWORD) -> str:
    """`url` (platform-db's owner's) logging in as the API's role instead."""
    own = make_url(url).set(username=ROLE, password=password)
    return own.render_as_string(hide_password=False)
