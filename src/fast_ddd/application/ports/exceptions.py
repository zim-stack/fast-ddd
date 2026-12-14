"""Errors that unit of work and repository adapters raise to the application layer.

Adapters translate their database's own errors into these, so application code
can react to *what happened* (a duplicate, a conflict) without importing any
database driver. Every translated error keeps the original as `__cause__`.
"""

from http import HTTPStatus
from typing import ClassVar

from fast_ddd.application.exceptions import ApplicationError


class UnitOfWorkStateError(RuntimeError):
    """A unit of work or repository was used in a way its lifecycle forbids.

    This is a programming error, not a business or infrastructure failure, so
    it is a plain `RuntimeError` and is never translated or retried. Typical
    causes: entering a unit of work twice (it is single-use), or using a
    repository after the `async with` block that created it has ended.
    """


class TransientError(ApplicationError):
    """A failure that may disappear if the whole use case is run again.

    Retry policies can test for it (`isinstance(error, TransientError)` or
    `error.retryable`) without knowing which database produced it. The library
    never retries by itself: re-running a use case is the caller's decision,
    because only the caller knows whether the use case is safe to repeat.
    """

    retryable: ClassVar[bool] = True
    message = "A temporary failure occurred; running the operation again may succeed"
    error_code = "TRANSIENT_ERROR"
    status_code = HTTPStatus.SERVICE_UNAVAILABLE


class ConcurrencyError(TransientError):
    """The transaction lost a race against a concurrent one.

    Raised for an optimistic-lock conflict (another transaction changed the
    aggregate since it was loaded), a serialization failure, or a deadlock
    that the database resolved by aborting this transaction. Re-running the
    use case from the start (so it loads fresh data) is the usual remedy.
    """

    message = "The data was changed concurrently by another transaction"
    error_code = "CONCURRENCY_CONFLICT"
    status_code = HTTPStatus.CONFLICT


class DuplicateError(ApplicationError):
    """A unique constraint rejected the write.

    Raised when two transactions try to store the same unique value, or a use
    case stores a value that already exists and did not check first. It is
    *not* transient: running the same use case again fails the same way.

    Attributes:
        constraint: The violated constraint's name where the database reports
            one (for example `uq_users_email`), otherwise `None`. Use it to turn
            a generic duplicate into a precise domain error.
    """

    message = "A record with the same unique value already exists"
    error_code = "DUPLICATE"
    status_code = HTTPStatus.CONFLICT

    def __init__(
        self, message: str | None = None, *, constraint: str | None = None
    ) -> None:
        super().__init__(message)
        self.constraint = constraint
