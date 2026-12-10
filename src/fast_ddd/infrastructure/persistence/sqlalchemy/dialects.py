"""What each database can do, and the statements that differ between them.

The repository never branches on a database name. It asks `capabilities_for()`
what the connected database supports and calls the helpers here for the few
statements that differ. Supporting another DBMS means registering its
capabilities with `register_dialect()`; until then it is treated as supporting
nothing optional, and the optional repository operations raise
`UnsupportedCapabilityError` instead of silently doing something else.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from enum import Enum, auto
from typing import Any, ClassVar, Protocol

from sqlalchemy import Executable, Table, inspect
from sqlalchemy.exc import DBAPIError

# (orm_cls, rows, index_elements) -> an INSERT ... ON CONFLICT DO NOTHING ... RETURNING id
InsertIgnoreFactory = Callable[
    [type, Sequence[dict[str, Any]], Sequence[Any]], Executable
]


class ErrorKind(Enum):
    """The database errors a unit of work translates for the application layer."""

    UNIQUE_VIOLATION = auto()  # a unique or primary-key constraint rejected the write
    CONFLICT = auto()  # serialization failure, deadlock, or a busy database: retryable


ErrorClassifier = Callable[[DBAPIError], ErrorKind | None]
"""Decides which `ErrorKind`, if any, a database error is."""


class MappedRow(Protocol):
    """Any mapped ORM class: an aggregate root or an inner (child) table."""

    __table__: ClassVar[Table]


@dataclass(frozen=True)
class DialectCapabilities:
    """The optional features of one database.

    Attributes:
        row_locks: Supports `SELECT ... FOR UPDATE`.
        nowait: Supports failing at once instead of waiting for a lock.
        sequences: Has database sequences (for `Repository.next_id`).
        insert_ignore: Builds a conflict-safe bulk INSERT that returns the ids
            it inserted, or `None` if the database cannot.
        lock_not_available_sqlstates: SQLSTATE codes meaning "the row is locked
            by someone else", translated into `LockNotAvailableError`.
        skip_locked: Supports `FOR UPDATE SKIP LOCKED`, which lets several
            outbox relays take different rows without waiting for each other.
        serializes_writers: Only one writer runs at a time (SQLite), so a
            relay does not need row locks to avoid taking the same record twice.
        classify_error: Recognises the database's unique-violation and
            conflict errors, for translation into application errors.
    """

    row_locks: bool = False
    nowait: bool = False
    sequences: bool = False
    insert_ignore: InsertIgnoreFactory | None = None
    lock_not_available_sqlstates: frozenset[str] = field(default_factory=frozenset)
    skip_locked: bool = False
    serializes_writers: bool = False
    classify_error: ErrorClassifier | None = None


def _postgresql_insert_ignore(
    orm_cls: type[MappedRow],
    rows: Sequence[dict[str, Any]],
    index_elements: Sequence[Any],
) -> Executable:
    from sqlalchemy.dialects.postgresql import insert

    primary_key = inspect(orm_cls).primary_key

    return (
        insert(orm_cls)
        .values(list(rows))
        .on_conflict_do_nothing(index_elements=index_elements)
        .returning(*primary_key)
    )


def _sqlite_insert_ignore(
    orm_cls: type[MappedRow],
    rows: Sequence[dict[str, Any]],
    index_elements: Sequence[Any],
) -> Executable:
    from sqlalchemy.dialects.sqlite import insert

    primary_key = inspect(orm_cls).primary_key

    return (
        insert(orm_cls)
        .values(list(rows))
        .on_conflict_do_nothing(index_elements=index_elements)
        .returning(*primary_key)
    )


_POSTGRESQL_ERRORS: dict[str, ErrorKind] = {
    "23505": ErrorKind.UNIQUE_VIOLATION,  # unique_violation
    "40001": ErrorKind.CONFLICT,  # serialization_failure
    "40P01": ErrorKind.CONFLICT,  # deadlock_detected
}


def _postgresql_classify(exc: DBAPIError) -> ErrorKind | None:
    code = sqlstate_of(exc)
    return None if code is None else _POSTGRESQL_ERRORS.get(code)


_SQLITE_UNIQUE_ERRORS = frozenset(
    {"SQLITE_CONSTRAINT_UNIQUE", "SQLITE_CONSTRAINT_PRIMARYKEY"}
)
_SQLITE_BUSY_PREFIXES = ("SQLITE_BUSY", "SQLITE_LOCKED")


def _sqlite_error_name(exc: DBAPIError) -> str | None:
    """`sqlite_errorname` of the driver error (Python 3.11+), if present."""
    err: BaseException | None = exc.orig
    while err is not None:
        name = getattr(err, "sqlite_errorname", None)
        if isinstance(name, str):
            return name
        err = err.__cause__
    return None


def _sqlite_classify(exc: DBAPIError) -> ErrorKind | None:
    name = _sqlite_error_name(exc)
    if name is None:
        return None
    if name in _SQLITE_UNIQUE_ERRORS:
        return ErrorKind.UNIQUE_VIOLATION
    if name.startswith(_SQLITE_BUSY_PREFIXES):
        return ErrorKind.CONFLICT
    return None


_REGISTRY: dict[str, DialectCapabilities] = {
    "postgresql": DialectCapabilities(
        row_locks=True,
        nowait=True,
        sequences=True,
        insert_ignore=_postgresql_insert_ignore,
        lock_not_available_sqlstates=frozenset({"55P03"}),  # lock_not_available
        skip_locked=True,
        classify_error=_postgresql_classify,
    ),
    # SQLite locks the whole database, not rows: SELECT ... FOR UPDATE does not exist.
    "sqlite": DialectCapabilities(
        insert_ignore=_sqlite_insert_ignore,
        serializes_writers=True,
        classify_error=_sqlite_classify,
    ),
}

_NOTHING = DialectCapabilities()


def register_dialect(name: str, capabilities: DialectCapabilities) -> None:
    """Teach the repository what another database supports.

    Args:
        name: SQLAlchemy's dialect name (`engine.dialect.name`).
        capabilities: Its optional features.
    """
    _REGISTRY[name] = capabilities


def capabilities_for(dialect_name: str) -> DialectCapabilities:
    """Capabilities of a database; unknown databases support nothing optional."""
    return _REGISTRY.get(dialect_name, _NOTHING)


def sqlstate_of(exc: DBAPIError) -> str | None:
    """The SQLSTATE code of a database error, if the driver exposes one.

    Drivers wrap each other (SQLAlchemy -> adapter -> driver), so the chain is
    walked until something carries a code.
    """
    err: BaseException | None = exc.orig
    while err is not None:
        code = getattr(err, "sqlstate", None) or getattr(err, "pgcode", None)
        if isinstance(code, str):
            return code
        err = err.__cause__
    return None


def is_lock_not_available(exc: DBAPIError, capabilities: DialectCapabilities) -> bool:
    """True if a database error means "someone else holds the lock"."""
    return sqlstate_of(exc) in capabilities.lock_not_available_sqlstates


def insert_values(orm: object) -> dict[str, Any]:
    """Column values explicitly set on a (transient) stored object.

    Used to build a bulk INSERT from objects the mapper created. Columns the
    caller never set are left out, so the database's own defaults apply (for
    example the optimistic-lock `version` or a `created_at`), without this
    library having to know their names.
    """
    state = inspect(orm)
    return {
        attr.key: state.dict[attr.key]
        for attr in state.mapper.column_attrs
        if attr.key in state.dict
    }
