"""SQLAlchemy (async) unit of work.

    class CatalogUow(AlchemyUnitOfWork):
        @cached_property
        def refresh_tokens(self) -> RefreshTokenRepository:
            return AlchemyRefreshTokenRepository(self)

    uow_factory = AlchemyUowFactory(CatalogUow, session_factory, event_publisher=bus)

    async with uow_factory() as uow:
        token = await uow.refresh_tokens.get_by_token(raw)
        ...

The unit of work **owns its session**: it creates one from the session factory
when the block is entered and closes it when the block ends, so nothing else
can have started work on it. Repositories are created inside the block (the
`cached_property` pattern above) and read the session through the unit of work
on every call, so a repository used after the block ended raises
`UnitOfWorkStateError` instead of quietly starting a new transaction.
"""

from collections.abc import Sequence
from functools import cached_property
from typing import Any, ClassVar, override

from sqlalchemy import event
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm.exc import StaleDataError

from fast_ddd.application.ports.event_publisher import EventPublisher
from fast_ddd.application.ports.exceptions import ConcurrencyError, UnitOfWorkStateError
from fast_ddd.infrastructure.persistence.outbox import OutboxWriter
from fast_ddd.infrastructure.persistence.sqlalchemy.dialects import capabilities_for
from fast_ddd.infrastructure.persistence.sqlalchemy.errors import (
    translate_database_error,
)
from fast_ddd.infrastructure.persistence.sqlalchemy.flush_order import FlushOrder
from fast_ddd.infrastructure.persistence.sqlalchemy.outbox import (
    AlchemyOutboxRepository,
)
from fast_ddd.infrastructure.persistence.uow_base import (
    DispatchErrorCallback,
    UnitOfWorkBase,
)
from fast_ddd.infrastructure.persistence.uow_identity_map import Entry, Status


class AlchemyUnitOfWork(UnitOfWorkBase[AsyncSession]):
    """Single-use unit of work on an async SQLAlchemy session.

    Pass either a `session_factory` (normal use: the unit of work creates and
    closes its own session) or an existing `session` (for tests that need to
    control the session, for example to run inside an outer transaction). A
    borrowed session must be clean, because the unit of work takes over its
    whole transaction, and it is not closed afterwards.

    Class attributes to set in a subclass:

    * `flush_order`: ORM classes to flush first, parents first, for a
      dependency the schema cannot express (see `flush_order` module docs).
    * `outbox_orm_cls`: the model (built from `OutboxMixin`) that stores the
      transactional outbox. Needed when `outbox_writer` is given, and by
      `relay_once`.

    Args:
        session_factory: Creates the session on entry. Mutually exclusive with
            `session`.
        session: A clean session to borrow. Mutually exclusive with
            `session_factory`.
        outbox_writer: Switches the transactional outbox on.
        event_publisher: Receives committed domain events after the commit.
        on_dispatch_error: Called if publishing failed after the commit.

    Raises:
        TypeError: If not exactly one of `session_factory` and `session` is given.
    """

    flush_order: ClassVar[Sequence[type[Any]]] = ()
    outbox_orm_cls: ClassVar[type[Any] | None] = None

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession] | None = None,
        *,
        session: AsyncSession | None = None,
        outbox_writer: OutboxWriter | None = None,
        event_publisher: EventPublisher | None = None,
        on_dispatch_error: DispatchErrorCallback | None = None,
    ) -> None:
        if (session_factory is None) == (session is None):
            raise TypeError("pass exactly one of `session_factory` and `session`")
        super().__init__(
            outbox_writer=outbox_writer,
            event_publisher=event_publisher,
            on_dispatch_error=on_dispatch_error,
        )
        self._session_factory = session_factory
        self._borrowed = session
        # Set by SQLAlchemy's `after_flush` event, which fires for EVERY flush:
        # the ones this class triggers, but also autoflush before a query and
        # the flush inside `commit()`. After a flush the session forgets its
        # pending changes (`new`, `dirty`, `deleted` are empty), so this flag is
        # the only record that writes are sitting uncommitted in the transaction.
        self._flushed = False
        self._listening = False

    # -- Outbox ---------------------------------------------------------------------

    @cached_property
    def outbox(self) -> AlchemyOutboxRepository:
        """The outbox storage bound to this transaction (used by `relay_once`)."""
        if self.outbox_orm_cls is None:
            raise UnitOfWorkStateError(
                f"{type(self).__name__}.outbox_orm_cls is not set; point it at a "
                "model built from OutboxMixin to use the outbox"
            )
        return AlchemyOutboxRepository(self, self.outbox_orm_cls)

    @override
    def _outbox_repository(self) -> AlchemyOutboxRepository:
        return self.outbox

    # -- Backend hooks ----------------------------------------------------------------

    @override
    async def _open(self) -> None:
        session = self._borrowed if self._borrowed is not None else self._new_session()
        self._session = session
        if session.in_transaction():
            raise UnitOfWorkStateError(
                "The session already has a transaction in progress. The unit of work "
                "takes over the whole transaction, so give it a clean session, or a "
                "session factory so it creates its own."
            )
        await session.begin()
        event.listen(session.sync_session, "after_flush", self._after_flush)
        self._listening = True
        self._flushed = False

    def _new_session(self) -> AsyncSession:
        assert self._session_factory is not None  # guaranteed by __init__
        return self._session_factory()

    @override
    async def _commit(self) -> None:
        await self._live_session().commit()

    @override
    async def _rollback(self) -> None:
        await self._live_session().rollback()

    @override
    async def _close(self) -> None:
        session = self._session
        if session is None:
            return
        if self._listening:
            event.remove(session.sync_session, "after_flush", self._after_flush)
            self._listening = False
        if self._borrowed is None:  # a borrowed session belongs to its owner
            await session.close()

    @override
    async def _flush(self) -> None:
        """Write the tracked aggregates in three phases, in dependency order.

        See the `flush_order` module for the algorithm and its limitations.
        """
        session = self._live_session()
        order = FlushOrder(self.flush_order)
        imap = self._identity_map
        entries = list(imap.values())
        await self._flush_inserts(
            session, order, [e for e in entries if e.status is Status.NEW]
        )
        changed = [
            e for e in entries if e.status is Status.CLEAN and imap.has_changed(e)
        ]
        await self._flush_updates(session, order, changed)
        removed = [
            e for e in entries if e.status is Status.REMOVED and e.orm is not None
        ]
        await self._flush_deletes(session, order, removed)

    async def _flush_inserts(
        self, session: AsyncSession, order: FlushOrder, entries: list[Entry]
    ) -> None:
        rows = [self._mapper_of(e).agg_to_orm(e.agg) for e in entries]
        for group in order.groups(rows, lambda row: row):
            session.add_all(group)
            await session.flush()

    async def _flush_updates(
        self, session: AsyncSession, order: FlushOrder, entries: list[Entry]
    ) -> None:
        for group in order.groups(entries, lambda e: e.orm):
            for entry in group:
                self._mapper_of(entry).update_orm_from_agg(entry.orm, entry.agg)
            await session.flush()

    async def _flush_deletes(
        self, session: AsyncSession, order: FlushOrder, entries: list[Entry]
    ) -> None:
        for group in order.groups(entries, lambda e: e.orm, reverse=True):
            for entry in group:
                await session.delete(entry.orm)
            await session.flush()

    @staticmethod
    def _mapper_of(entry: Entry) -> Any:
        if entry.mapper is None:
            raise UnitOfWorkStateError(f"{entry.status.name} entry has no mapper")
        return entry.mapper

    @override
    def _translate_error(self, failure: BaseException) -> Exception | None:
        """Map an optimistic-lock conflict or a recognised database error."""
        if isinstance(failure, StaleDataError):
            return ConcurrencyError(
                "Optimistic lock conflict: another transaction modified this "
                "aggregate concurrently"
            )
        if isinstance(failure, DBAPIError):
            dialect = self._live_session().get_bind().dialect.name
            return translate_database_error(failure, capabilities_for(dialect))
        return None

    @override
    async def _verify_closed(self) -> None:
        """Fail loudly if the transaction is still open with writes in it.

        After the commit sequence nothing should be pending. If a transaction is
        still open AND writes were flushed (or are pending), a commit was skipped
        or did not take effect, and silently closing the session would lose them.
        Reads that merely left a transaction open are harmless and ignored.
        """
        session = self._live_session()
        if not session.in_transaction():
            return
        has_writes = (
            self._flushed
            or bool(session.dirty or session.new or session.deleted)
            or self._identity_map.has_pending_writes
        )
        if not has_writes:
            return
        await session.rollback()
        self._mark_rolled_back()
        raise UnitOfWorkStateError(
            f"{type(self).__name__} exited without commit or rollback; its pending "
            "writes were rolled back"
        )

    def _live_session(self) -> AsyncSession:
        """The session regardless of phase (hooks run while committing or rolling back)."""
        if self._session is None:
            raise UnitOfWorkStateError(f"{type(self).__name__} has no session")
        return self._session

    def _after_flush(self, _session: Any, _flush_context: Any) -> None:
        """SQLAlchemy `after_flush` listener: record that a flush happened."""
        self._flushed = True


class AlchemyUowFactory[U: AlchemyUnitOfWork]:
    """Creates a fresh, not yet entered unit of work on every call.

        factory = AlchemyUowFactory(CatalogUow, session_factory, event_publisher=bus)

        async with factory() as uow:
            ...

    `uow_cls` is built with `AlchemyUnitOfWork`'s constructor arguments, so a
    subclass that overrides `__init__` must keep that signature.

    Because a unit of work owns its session, calling the factory costs nothing
    until the block is entered, and `async with factory() as uow:` is already
    the single block that opens and closes everything.

    Args:
        uow_cls: The unit of work class to instantiate.
        session_factory: Passed to every unit of work it creates.
        outbox_writer: Passed on (shared: it holds no per-transaction state).
        event_publisher: Passed on.
        on_dispatch_error: Passed on.
    """

    def __init__(
        self,
        uow_cls: type[U],
        session_factory: async_sessionmaker[AsyncSession],
        *,
        outbox_writer: OutboxWriter | None = None,
        event_publisher: EventPublisher | None = None,
        on_dispatch_error: DispatchErrorCallback | None = None,
    ) -> None:
        self._uow_cls = uow_cls
        self._session_factory = session_factory
        self._outbox_writer = outbox_writer
        self._event_publisher = event_publisher
        self._on_dispatch_error = on_dispatch_error

    def __call__(self) -> U:
        return self._uow_cls(
            self._session_factory,
            outbox_writer=self._outbox_writer,
            event_publisher=self._event_publisher,
            on_dispatch_error=self._on_dispatch_error,
        )

    def transaction(self) -> U:
        """Same as calling the factory; reads as intent: `async with factory.transaction()`."""
        return self()
