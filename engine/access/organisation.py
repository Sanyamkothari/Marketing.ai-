"""The organisation this installation belongs to: one name, shown to everyone who signs in.

One installation serves one organisation. Its users, roles and campaigns are that organisation's, so the name is
what ties an Admin and the people they add to "the same account". A second organisation runs a second installation.

**Where it is kept.** The platform database's key/value table, `platform_setting`, under `organisation:name`, the same
way `engine.access.preferences` keeps display choices. No table and no column are added, so there is no migration. An
installation set up before this existed has no row; its name is `None` and the screens fall back to the product name.

The name is not a secret and not anyone's personal data. It is trimmed, at most `MAX_NAME_LENGTH` characters, and may
not be empty.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Final

from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session

from engine.platform_db import PLATFORM_SETTING_TABLE, PlatformSettingRow, create_tables
from engine.utils.time import utc_now

__all__ = ["MAX_NAME_LENGTH", "ORGANISATION_KEY", "OrganisationError", "SqlOrganisationStore", "clean_name"]

ORGANISATION_KEY: Final[str] = "organisation:name"
"""The `platform_setting` key that holds the organisation's name."""

MAX_NAME_LENGTH: Final[int] = 80


class OrganisationError(ValueError):
    """The name given is not one the organisation can carry. `code` is `ORGANISATION_NAME_INVALID`."""

    code: Final[str] = "ORGANISATION_NAME_INVALID"


def clean_name(value: str) -> str:
    """`value` trimmed, with runs of whitespace made one space; `OrganisationError` when empty or too long."""
    name = " ".join(str(value or "").split())
    if not name:
        raise OrganisationError("Give the organisation a name.")
    if len(name) > MAX_NAME_LENGTH:
        raise OrganisationError(f"The organisation's name can be at most {MAX_NAME_LENGTH} characters.")
    return name


class SqlOrganisationStore:
    """The organisation's name in `platform_setting` (no schema change; see the module docstring)."""

    def __init__(self, engine: Engine, *, clock: Callable[[], datetime] = utc_now) -> None:
        self._engine = engine
        self._clock = clock
        create_tables(engine, (PLATFORM_SETTING_TABLE,))

    def get_name(self) -> str | None:
        """The organisation's name, or `None` when it was never set."""
        with Session(self._engine) as session:
            row = session.get(PlatformSettingRow, ORGANISATION_KEY)
            return None if row is None or not row.value else row.value

    def set_name(self, value: str) -> str:
        """Save the organisation's name (cleaned by `clean_name`) and answer it."""
        name = clean_name(value)
        at = self._clock()
        with Session(self._engine) as session:
            row = session.get(PlatformSettingRow, ORGANISATION_KEY)
            if row is None:
                session.add(PlatformSettingRow(key=ORGANISATION_KEY, value=name, updated_at=at))
            else:
                row.value = name
                row.updated_at = at
                session.add(row)
            try:
                session.commit()
            except IntegrityError:  # two first saves at once: the later one wins
                session.rollback()
                existing = session.get(PlatformSettingRow, ORGANISATION_KEY)
                if existing is None:
                    raise
                existing.value = name
                existing.updated_at = at
                session.add(existing)
                session.commit()
        return name
