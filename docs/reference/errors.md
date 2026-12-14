# Errors

Every error {{ project_name }} raises on purpose, where it comes from, and what to do
with it. Errors that carry an HTTP status are `ApplicationError`s, so one exception
handler can turn all of them into responses (see
[Use with SQLAlchemy](../learn/how-to/use-with-sqlalchemy.md#wire-it-into-fastapi)).

## Application errors

All of these live in `fast_ddd.application` and derive from `ApplicationError`, which
carries three attributes: `message`, `error_code` and `status_code` (default `400`).

| Error | Raised when | `status_code` | `error_code` | Retryable |
|---|---|---|---|---|
| `ConcurrencyError` | Another transaction changed the aggregate since it was loaded (optimistic lock), or the database aborted this transaction for a serialization failure, a deadlock, or a busy database | `409` | `CONCURRENCY_CONFLICT` | Yes |
| `DuplicateError` | A unique or primary-key constraint rejected a write | `409` | `DUPLICATE` | No |
| `UnsupportedCapabilityError` | An operation the database or adapter does not offer, such as row locks on SQLite or a sequence-backed `next_id()` | `501` | `UNSUPPORTED_CAPABILITY` | No |
| `TransientError` | *(base class)* A failure that may disappear if the whole use case runs again | `503` | `TRANSIENT_ERROR` | Yes |

- `ConcurrencyError` derives from `TransientError`, which has `retryable = True`. Test
  `isinstance(error, TransientError)` in a retry policy, or read `error.retryable`. See
  [Handle concurrent updates](../learn/how-to/handle-concurrency.md).
- `DuplicateError` has a `constraint` attribute: the violated constraint's name when
  the database reports one (`uq_users_email` on PostgreSQL), or the columns on SQLite
  (`users.email`), or `None`. Use it to turn a generic duplicate into a precise domain
  error.
- Every translated error keeps the original database error as `__cause__`.

## Infrastructure errors

These derive from `InfrastructureError` and describe the persistence adapter's own
failures.

| Error | Raised when |
|---|---|
| `LockNotAvailableError` | `get_by_id_for_update(..., nowait=True)` found the row locked by another transaction. The database's own error (PostgreSQL SQLSTATE `55P03`) is translated into this one. |
| `StaleAggregateError` | `get_by_id_for_update` was asked for an aggregate that is already tracked and has unsaved changes (or was added in this transaction). Refreshing it would discard those changes. Take the lock first, then change the aggregate. |

## Lifecycle errors

`UnitOfWorkStateError` derives from `RuntimeError`, not `ApplicationError`: it signals a
**programming mistake**, so it is never translated, retried or mapped to a status.

| Situation | Message starts with |
|---|---|
| Entering a unit of work a second time | `... is single-use and was already entered` |
| Using a repository, or `uow.session`, outside the `async with` block | `... has no open transaction` |
| Adding, loading or removing an aggregate outside a transaction | `Cannot register ... no active transaction` |
| Giving the unit of work a session that already has a transaction | `The session already has a transaction in progress` |
| The unit of work exited with writes still uncommitted (a skipped commit) | `... exited without commit or rollback` |
| Using the outbox without `outbox_orm_cls` | `... outbox_orm_cls is not set` |

## Configuration errors

These are `TypeError`s raised **when a class is defined or first used**, so a mistake
stops the application early. They are not meant to be caught.

| Where | Cause |
|---|---|
| `AggregateMapper`, `AlchemyRepository` subclass | The aggregate or ORM class was not bound with type arguments, bound to a `TypeVar` without `abstract=True`, or inherited two conflicting bindings. |
| `PolymorphicMapper` | `mappers` is missing, lists something that is not a bound mapper, maps a class that is not a subclass of the base, or two mappers handle the same class. |
| `FlatAggregateMapper.validate()` | A snapshot field has no column, a value object or container field has no `TypeDecorator` column, a relationship is involved, or a column cannot be filled on insert. The message lists every problem. |
| `AlchemyRepository.validate()` | The model has no `version` column while `versioned` is on. |
| `AlchemyUnitOfWork(...)` | Neither or both of `session_factory` and `session` were given. |

## Errors from your own code

- **Domain rules** are yours: derive them from `DomainError` (the tutorial's
  `OrderError`). They are raised by aggregates, from commands and from
  `validate_invariants`.
- `Aggregate.to_snapshot()` runs `validate_invariants`, so writing an aggregate whose
  invariants are broken raises your domain error **from the unit of work's commit**, and
  the transaction rolls back.
