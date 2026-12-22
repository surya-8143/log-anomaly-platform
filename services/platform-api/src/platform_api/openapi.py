"""The API's OpenAPI document, kept in `contracts/openapi.json` (ADR 0060). The dashboard's
typed client is generated from that file (Phase 7), so a change to a route is a change to
the file, reviewed with the code; `platform-api openapi --check` (task lint:contracts)
fails when the two differ.

The document comes from the code alone: settings at their defaults, never the
environment's or .env's (task puts .env into the environment), so every machine writes
the same bytes.
"""

from __future__ import annotations

import json
import secrets
from pathlib import Path
from typing import Any

from pydantic import SecretStr
from pydantic_settings import BaseSettings, PydanticBaseSettingsSource
from sqlalchemy import create_engine

from platform_api.app import create_app
from platform_api.config import Settings
from platform_api.controller import Controller
from platform_api.registry import Registry

DOCUMENT = Path("contracts") / "openapi.json"


class _Defaults(Settings):
    """The settings' defaults, with nothing read from the environment or a file."""

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        return (init_settings,)


def document() -> dict[str, Any]:
    """The app's OpenAPI document. Nothing is connected to: the app is only built."""
    # The app needs a signing key to be built; none is in the document.
    settings = _Defaults(jwt_secret=SecretStr(secrets.token_urlsafe(32)))
    engine = create_engine(settings.database_url)
    registry = Registry(settings.registry_url)
    controller = Controller(settings.chaos_url, None)
    try:
        app = create_app(settings, engine=engine, registry=registry, controller=controller)
        return app.openapi()
    finally:
        controller.close()
        registry.close()
        engine.dispose()


def render() -> str:
    """The document as it is kept: JSON indented by 2, UTF-8, one newline at the end."""
    return json.dumps(document(), indent=2, ensure_ascii=False) + "\n"


def write(path: Path) -> None:
    path.write_text(render(), encoding="utf-8", newline="\n")


def is_current(path: Path) -> bool:
    """Whether `path` holds exactly the document the code makes."""
    try:
        return path.read_text(encoding="utf-8") == render()
    except FileNotFoundError:
        return False
