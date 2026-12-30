"""Shared column helpers."""

from __future__ import annotations

from enum import StrEnum

from sqlalchemy import Enum as SAEnum


def enum_type(enum_cls: type[StrEnum], name: str) -> SAEnum:
    """A portable, migration friendly enum.

    ``native_enum=False`` renders a ``VARCHAR`` plus a ``CHECK`` constraint rather
    than a PostgreSQL ``ENUM`` type.  Adding a value then becomes an ordinary
    constraint change instead of a ``ALTER TYPE`` that cannot run inside a
    transaction.
    """
    return SAEnum(
        enum_cls,
        name=name,
        native_enum=False,
        validate_strings=True,
        values_callable=lambda cls: [member.value for member in cls],
        length=64,
    )
