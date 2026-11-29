"""Repository port: how the application layer loads and saves aggregates.

The port knows nothing about databases. An adapter (SQLAlchemy, an in-memory
fake, ...) implements it. A repository only *registers* changes with the unit
of work; nothing is written until the unit of work commits.
"""

from abc import ABC, abstractmethod
from uuid import UUID

from fast_ddd.application.exceptions import UnsupportedCapabilityError


class Repository[A, I = UUID](ABC):
    """Repository contract.

    Type Parameters:
        A: The aggregate class.
        I: The aggregate's id type. Defaults to `UUID`.

    `get_by_id`, `add` and `remove` are required. The other operations are
    optional capabilities: the defaults raise `UnsupportedCapabilityError`, so
    an adapter implements only what its database supports.
    """

    @abstractmethod
    async def get_by_id(self, id_: I) -> A | None:
        """Fetch one aggregate by id and track it in the unit of work.

        Within one unit of work the same id always returns the same object.
        Returns `None` if there is no such aggregate, and also if it has been
        removed in this unit of work.
        """
        ...

    @abstractmethod
    def add(self, agg: A) -> None:
        """Register a brand-new aggregate with the unit of work.

        Nothing is written yet. The aggregate is inserted when the unit of work
        commits.
        """
        ...

    @abstractmethod
    def remove(self, agg: A) -> None:
        """Register a tracked aggregate for deletion.

        Nothing is deleted yet. The row is deleted when the unit of work
        commits.
        """
        ...

    async def get_by_id_for_update(self, id_: I, *, nowait: bool = False) -> A | None:
        """Fetch one aggregate and lock its row until the transaction ends.

        Use it for pessimistic locking, when concurrent writers must wait for
        each other instead of failing with an optimistic-lock conflict.

        Args:
            id_: The aggregate's id.
            nowait: Fail immediately instead of waiting if another transaction
                holds the lock.

        Raises:
            UnsupportedCapabilityError: If the repository or database cannot
                lock rows.
        """
        raise UnsupportedCapabilityError(
            f"{type(self).__name__} does not support get_by_id_for_update()"
        )

    async def next_id(self) -> I:
        """Return a fresh id for a new aggregate.

        Ids are always generated *before* the aggregate exists, never by the
        database on insert. Adapters implement this for the id types they can
        generate (UUIDs everywhere, sequence values where the database has
        sequences).

        Raises:
            UnsupportedCapabilityError: If this adapter cannot generate ids.
        """
        raise UnsupportedCapabilityError(
            f"{type(self).__name__} does not support next_id()"
        )
