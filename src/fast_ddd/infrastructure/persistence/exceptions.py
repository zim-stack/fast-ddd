"""Errors raised by the persistence adapters."""

from fast_ddd.infrastructure.exceptions import InfrastructureError


class LockNotAvailableError(InfrastructureError):
    """A row lock could not be taken because another transaction holds it.

    Raised by `get_by_id_for_update(..., nowait=True)`. Adapters translate the
    database's own error (for example PostgreSQL's SQLSTATE 55P03) into this
    one, so callers do not depend on a driver.
    """

    message = "The row is locked by another transaction"


class StaleAggregateError(InfrastructureError):
    """A locked re-read was asked for an aggregate that has unsaved changes.

    `get_by_id_for_update` refreshes an already-tracked aggregate from the
    database. If that aggregate has been modified in this unit of work, the
    refresh would silently discard the modification, so it is refused.
    Take the lock first, then change the aggregate.
    """

    message = "The aggregate has unsaved changes and cannot be refreshed"
