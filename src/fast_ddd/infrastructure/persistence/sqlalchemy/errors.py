"""Translating SQLAlchemy and driver errors into application-level errors."""

import re
from collections.abc import Iterator

from sqlalchemy.exc import DBAPIError

from fast_ddd.application.ports.exceptions import ConcurrencyError, DuplicateError
from fast_ddd.infrastructure.persistence.sqlalchemy.dialects import (
    DialectCapabilities,
    ErrorKind,
)

_SQLITE_UNIQUE_MESSAGE = re.compile(r"UNIQUE constraint failed: (.+)")


def _chain(exc: DBAPIError) -> Iterator[BaseException]:
    """The driver error and the errors it wraps, outermost first."""
    err: BaseException | None = exc.orig
    while err is not None:
        yield err
        err = err.__cause__


def constraint_name(exc: DBAPIError) -> str | None:
    """The name of the violated constraint, if the database says which.

    PostgreSQL drivers expose it directly (`constraint_name`, or
    `diag.constraint_name` for psycopg). SQLite only names the columns in its
    message (`UNIQUE constraint failed: tokens.token`), which is returned as the
    best available identifier.
    """
    for err in _chain(exc):
        name = getattr(err, "constraint_name", None) or getattr(
            getattr(err, "diag", None), "constraint_name", None
        )
        if isinstance(name, str):
            return name
        match = _SQLITE_UNIQUE_MESSAGE.search(str(err))
        if match:
            return match.group(1).strip()
    return None


def translate_database_error(
    exc: DBAPIError, capabilities: DialectCapabilities
) -> Exception | None:
    """Map a database error to an application error, or `None` if it is not one.

    A unique violation becomes `DuplicateError` (carrying the constraint name),
    a serialization failure, deadlock or busy database becomes
    `ConcurrencyError`. Everything else, including errors from databases with no
    classifier registered, is left alone for the caller to propagate unchanged.
    """
    classify = capabilities.classify_error
    kind = classify(exc) if classify is not None else None
    if kind is ErrorKind.UNIQUE_VIOLATION:
        return DuplicateError(constraint=constraint_name(exc))
    if kind is ErrorKind.CONFLICT:
        return ConcurrencyError(
            "The transaction conflicted with a concurrent one; run the use case again"
        )
    return None
