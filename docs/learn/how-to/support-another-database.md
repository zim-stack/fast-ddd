<!-- docs-test: uses tutorial -->
# Support another database

The library is tested with PostgreSQL and SQLite. Other databases that SQLAlchemy
supports work for the basics (loading, saving, optimistic locking), but a few
features depend on what the database can do. This guide shows how to tell the library
what yours supports.

## What differs between databases

The repository never branches on a database name. It asks what the connected database
supports, and the answer comes from a **registry** keyed by SQLAlchemy's dialect name
(`engine.dialect.name`). A database that is not registered is treated as supporting
**nothing optional**: the optional operations raise `UnsupportedCapabilityError` instead
of silently doing something else.

Each registry entry is a `DialectCapabilities`:

| Field | Meaning | Used by |
|---|---|---|
| `row_locks` | Supports `SELECT ... FOR UPDATE` | `get_by_id_for_update` |
| `nowait` | Can fail at once instead of waiting for a lock | `get_by_id_for_update(nowait=True)` |
| `lock_not_available_sqlstates` | SQLSTATE codes meaning "the row is locked" | translated into `LockNotAvailableError` |
| `sequences` | Has database sequences | `next_id()` with `id_sequence` |
| `insert_ignore` | Builds a conflict-safe bulk `INSERT` that returns the inserted ids | `_insert_if_not_exist` |
| `skip_locked` | Supports `FOR UPDATE SKIP LOCKED` | parallel outbox relays |
| `serializes_writers` | Only one writer runs at a time (SQLite) | a single outbox relay without row locks |
| `classify_error` | Recognises unique violations and conflicts | translation to `DuplicateError` and `ConcurrencyError` |

## Register a database

Register capabilities once, at start-up, before the first request. The classifier is
the part that needs your database's error codes. This example is for MySQL; its error
numbers are `1062` (duplicate entry), `1213` (deadlock) and `1205` (lock wait timeout):

```python title="shop/infrastructure/mysql.py"
from sqlalchemy.exc import DBAPIError

from {{ import_name }}.infrastructure.persistence.sqlalchemy.dialects import (
    DialectCapabilities,
    ErrorKind,
    register_dialect,
)


def classify_mysql_error(exc: DBAPIError) -> ErrorKind | None:
    args = getattr(exc.orig, "args", ())
    code = args[0] if args else None
    if code == 1062:  # ER_DUP_ENTRY
        return ErrorKind.UNIQUE_VIOLATION
    if code in (1213, 1205):  # deadlock, lock wait timeout
        return ErrorKind.CONFLICT
    return None


def register_mysql() -> None:
    register_dialect(
        "mysql",
        DialectCapabilities(
            row_locks=True,
            nowait=True,
            skip_locked=True,  # MySQL 8.0 and later
            classify_error=classify_mysql_error,
        ),
    )
```

!!! warning "This is an example, not a tested adapter"
    The library's own tests run against PostgreSQL and SQLite. Treat a new
    registration as something to test against **your** database, especially the
    classifier: check which attribute your driver exposes the error code on.

Test the classifier on its own, with a stand-in for the driver error:

```python title="tests/test_mysql.py"
from sqlalchemy.exc import DBAPIError

from {{ import_name }}.application.ports.exceptions import ConcurrencyError, DuplicateError
from {{ import_name }}.infrastructure.persistence.sqlalchemy.dialects import capabilities_for
from {{ import_name }}.infrastructure.persistence.sqlalchemy.errors import translate_database_error

from shop.infrastructure.mysql import register_mysql


def driver_error(code: int) -> DBAPIError:
    return DBAPIError("INSERT ...", {}, Exception(code, "driver message"))


def test_mysql_errors_are_translated() -> None:
    register_mysql()
    capabilities = capabilities_for("mysql")

    assert isinstance(translate_database_error(driver_error(1062), capabilities), DuplicateError)
    assert isinstance(translate_database_error(driver_error(1213), capabilities), ConcurrencyError)
    assert translate_database_error(driver_error(1146), capabilities) is None  # unrelated
```

## What happens without it

For a database that is **not** registered:

| You do | You get |
|---|---|
| Load, add, remove, change aggregates; optimistic locking | Works |
| A unique constraint is violated | The raw SQLAlchemy `IntegrityError`, not `DuplicateError` |
| A deadlock or serialization failure | The raw database error, not `ConcurrencyError` |
| `get_by_id_for_update` | `UnsupportedCapabilityError` |
| `next_id()` with a sequence | `UnsupportedCapabilityError` |
| Relay the outbox | `UnsupportedCapabilityError` (parallel relays could publish a record twice) |

So registering a classifier is the first thing to do: it is what makes the errors your
application sees the same on every database.

## See also

- [Database support](../../reference/database-support.md) for what each supported
  database provides.
