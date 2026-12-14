"""Unit of work port: one business transaction.

A unit of work groups everything a use case changes into a single atomic
transaction. It is deliberately **single-use**: one instance is one
transaction. A use case that needs several transactions in a row creates one
unit of work per transaction, which is what a unit-of-work *factory* is for.

    async with uow:                      # begins the transaction
        order = await uow.orders.get_by_id(order_id)
        order.pay()                      # changes are tracked
    # leaving the block normally commits, leaving it with an exception rolls back

There is no public `commit()` or `rollback()`: a clean exit commits, and
raising inside the block is how a use case aborts. That keeps one obvious way
to end a transaction and makes it impossible to forget either.
"""

from abc import ABC, abstractmethod
from types import TracebackType
from typing import Protocol, Self


class UnitOfWork(ABC):
    """Application-layer contract of a unit of work.

    Entering the context opens the transaction. Leaving it commits on success
    and rolls back if the block raised. After the block the instance is spent:
    entering it again, or using a repository obtained from it, raises
    `UnitOfWorkStateError`.
    """

    @abstractmethod
    async def __aenter__(self) -> Self:
        """Open the transaction and return this unit of work."""
        ...

    @abstractmethod
    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        """Commit if the block succeeded, roll back if it raised.

        Never suppresses the block's exception.
        """
        ...

    @abstractmethod
    def assert_in_transaction(self) -> None:
        """Raise `UnitOfWorkStateError` unless the transaction is open."""
        ...


class UnitOfWorkFactory[U: UnitOfWork](Protocol):
    """Creates a fresh, not yet entered unit of work on every call.

    Use it where one use case needs more than one transaction, or where no
    request scope exists (background workers, activities, event handlers):

        async with uow_factory() as uow:
            ...
    """

    def __call__(self) -> U: ...
