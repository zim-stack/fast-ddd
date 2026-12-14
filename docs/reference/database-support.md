# Database support

What the SQLAlchemy persistence layer needs from a database, and what each tested
database provides. Features outside the basics are looked up in a registry by SQLAlchemy's
dialect name; see [Support another database](../learn/how-to/support-another-database.md)
to add one.

## Tested

| | PostgreSQL | SQLite |
|---|---|---|
| Driver | `asyncpg` | `aiosqlite` |
| Tested with | PostgreSQL 16 | the version bundled with Python 3.13 |
| SQLAlchemy | 2.x | 2.x |

Everything in the basic workflow (loading, adding, removing and changing aggregates,
optimistic locking, domain events, the transactional outbox) works on both.

## Capabilities

| Capability | PostgreSQL | SQLite | Unregistered database |
|---|---|---|---|
| Row locks, `get_by_id_for_update` | Yes | No | No |
| `nowait=True` | Yes | No | No |
| Lock-not-available error translated | Yes (`55P03`) | n/a | No |
| Sequences, `next_id()` with `id_sequence` | Yes | No | No |
| Conflict-safe bulk insert (`_insert_if_not_exist`) | Yes (`ON CONFLICT DO NOTHING`) | Yes | No |
| `SKIP LOCKED` (parallel outbox relays) | Yes | No | No |
| Writers serialised (one relay is safe without locks) | No | Yes | No |
| Unique violation becomes `DuplicateError` | Yes | Yes | No |
| Serialization failure, deadlock or busy database becomes `ConcurrencyError` | Yes | Busy only | No |

For a database that is **not registered**, the optional operations raise
`UnsupportedCapabilityError`, and database errors are raised as SQLAlchemy raised them.

## How errors are recognised

| Error | PostgreSQL | SQLite |
|---|---|---|
| Unique violation | SQLSTATE `23505` | `SQLITE_CONSTRAINT_UNIQUE`, `SQLITE_CONSTRAINT_PRIMARYKEY` |
| Serialization failure | SQLSTATE `40001` | n/a |
| Deadlock | SQLSTATE `40P01` | n/a |
| Busy or locked database | n/a | `SQLITE_BUSY*`, `SQLITE_LOCKED*` |
| Lock not available (`NOWAIT`) | SQLSTATE `55P03` | n/a |

SQLite reports the error name through `sqlite_errorname` on the driver's exception
(Python 3.11 and later).

## Column types

| Mixin or type | PostgreSQL | Other databases |
|---|---|---|
| `UuidPrimaryKey` (`Uuid`) | native `UUID` | `CHAR(32)` |
| `OutboxMixin.payload` | `JSONB` | generic `JSON` |
| `VersionedMixin.version` | `INTEGER`, default `1` | the same |

## What each database does differently

- **Isolation.** Transactions use the database's default isolation level. Under
  `SERIALIZABLE` on PostgreSQL, a serialization failure can occur at any statement, not
  only at commit, and surfaces as `ConcurrencyError`.
- **Foreign keys on SQLite.** SQLite does not enforce foreign keys unless each connection
  runs `PRAGMA foreign_keys=ON`. Enable it in tests, or the ordering of writes between
  aggregates is not checked.
- **In-memory SQLite.** `sqlite+aiosqlite:///:memory:` shares one connection between
  sessions, which is what tests need.
