"""Backend-agnostic unit of work.

`UnitOfWorkBase` owns everything that does not depend on the database: the
lifecycle, the order of the commit sequence, error handling, and event
delivery. A backend (SQLAlchemy today, a document database later) supplies the
few operations that do depend on it: open, flush, commit, roll back, close.

The commit sequence is fixed on purpose, because its order is what makes the
guarantees hold:

    1. collect the events the aggregates recorded        (before anything can fail)
    2. flush the tracked aggregates to the database
    3. write the outbox records                          (same transaction as 2)
    4. commit
    5. release the backend's resources
    6. publish the events in-process                     (only after a real commit)

Steps 1-4 either all take effect or none does. Step 6 happens after the commit,
so subscribers only ever see committed data, and a failing subscriber can never
turn a committed use case into a reported failure.
"""

import asyncio
import logging
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable, Sequence
from enum import Enum, auto
from types import TracebackType
from typing import Self, override

from fast_ddd.application.ports.event_publisher import EventPublisher
from fast_ddd.application.ports.exceptions import UnitOfWorkStateError
from fast_ddd.application.ports.outbox import OutboxRepository
from fast_ddd.application.ports.uow import UnitOfWork
from fast_ddd.domain.events import DomainEvent
from fast_ddd.infrastructure.persistence.outbox import OutboxWriter
from fast_ddd.infrastructure.persistence.uow_identity_map import (
    RecordedEvent,
    UowIdentityMap,
)

logger = logging.getLogger(__name__)

DispatchErrorCallback = Callable[[Exception, Sequence[DomainEvent]], None]
"""Called when publishing committed events failed, with the error and the events."""


class UowPhase(Enum):
    """Where a unit of work is in its single transaction."""

    NEW = auto()  # created, not entered yet
    ACTIVE = auto()  # inside `async with`: the transaction is open
    COMMITTED = auto()  # left the block normally and committed
    ROLLED_BACK = auto()  # the block raised, or the commit sequence failed


class UnitOfWorkBase[S](UnitOfWork, ABC):
    """Single-use unit of work with a fixed, safe commit sequence.

    Type Parameters:
        S: The backend's session type (for example `AsyncSession`).

    Args:
        outbox_writer: Switches the transactional outbox on. When given, the
            integration events mapped from the aggregates' domain events are
            stored in the same transaction as the aggregates.
        event_publisher: Receives the committed domain events, in-process,
            after the commit. When absent, events are simply dropped.
        on_dispatch_error: Called if the publisher fails after the commit.
            Publishing failures never propagate (the data is already
            committed), so this is where you alert or compensate.

    Lifecycle: `NEW -> ACTIVE -> COMMITTED | ROLLED_BACK`. An instance cannot
    be entered twice; create a new one (see `UnitOfWorkFactory`) for the next
    transaction. The backend's session exists only while the unit of work is
    active, and `session` refuses to hand it out otherwise, which is how a
    repository kept past the end of the block gets caught.
    """

    def __init__(
        self,
        *,
        outbox_writer: OutboxWriter | None = None,
        event_publisher: EventPublisher | None = None,
        on_dispatch_error: DispatchErrorCallback | None = None,
    ) -> None:
        self._phase = UowPhase.NEW
        self._session: S | None = None
        self._outbox_writer = outbox_writer
        self._event_publisher = event_publisher
        self._on_dispatch_error = on_dispatch_error
        self._identity_map = UowIdentityMap(lambda: self._phase is UowPhase.ACTIVE)

    # -- Public state -------------------------------------------------------

    @property
    def phase(self) -> UowPhase:
        """Where this unit of work is in its lifecycle."""
        return self._phase

    @property
    def committed(self) -> bool:
        """True once the transaction has committed."""
        return self._phase is UowPhase.COMMITTED

    @property
    def rolled_back(self) -> bool:
        """True once the transaction has been rolled back."""
        return self._phase is UowPhase.ROLLED_BACK

    @property
    def identity_map(self) -> UowIdentityMap:
        """The registry of aggregates tracked by this unit of work."""
        return self._identity_map

    @property
    def session(self) -> S:
        """The backend session of the open transaction.

        Raises:
            UnitOfWorkStateError: Before the block was entered or after it
                ended. Repositories read the session through this property on
                every operation, so using one after its block is an error.
        """
        self.assert_in_transaction()
        assert self._session is not None  # ACTIVE implies the backend opened one
        return self._session

    @override
    def assert_in_transaction(self) -> None:
        if self._phase is not UowPhase.ACTIVE:
            raise UnitOfWorkStateError(
                f"{type(self).__name__} has no open transaction (phase: "
                f"{self._phase.name}). Use it inside `async with`, and create "
                "a new unit of work for each transaction."
            )

    # -- Context manager ---------------------------------------------------------

    @override
    async def __aenter__(self) -> Self:
        """Open the transaction.

        Raises:
            UnitOfWorkStateError: If this unit of work was already used. It is
                single-use by design.
        """
        if self._phase is not UowPhase.NEW:
            raise UnitOfWorkStateError(
                f"{type(self).__name__} is single-use and was already entered "
                f"(phase: {self._phase.name}). Create a new unit of work for "
                "each transaction, for example with your unit-of-work factory."
            )
        try:
            await self._open()
        except BaseException:
            self._phase = UowPhase.ROLLED_BACK
            await self._release()
            raise
        self._phase = UowPhase.ACTIVE
        return self

    @override
    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        """Commit if the block succeeded, otherwise roll back.

        The block's own exception is never swallowed. Database errors that
        leave the block (or the commit sequence) are replaced by the
        application-level error `_translate_error` maps them to, with the
        original kept as `__cause__`.
        """
        if self._phase is not UowPhase.ACTIVE:
            raise UnitOfWorkStateError(
                f"{type(self).__name__} was left in phase {self._phase.name}, "
                "not ACTIVE"
            )
        recorded: list[RecordedEvent] = []
        try:
            if exc is None:
                recorded = await self._complete()
            else:
                await self._abort(exc)
        finally:
            await self._release()
        await self._dispatch(recorded)

    # -- Commit sequence --------------------------------------------------------------

    async def _complete(self) -> list[RecordedEvent]:
        """Run the commit sequence for a block that succeeded."""
        recorded = await self._commit_all()
        await self._verify_closed()
        return recorded

    async def _commit_all(self) -> list[RecordedEvent]:
        """Steps 1-4 of the commit sequence; roll back if any of them fails."""
        try:
            recorded = self._identity_map.pull_recorded_events()
            await self._flush()
            await self._write_outbox(recorded)
            await self._commit()
        except BaseException as failure:
            await self._roll_back()
            translated = self._translate_error(failure)
            if translated is None:
                raise
            raise translated from failure
        self._phase = UowPhase.COMMITTED
        return recorded

    async def _abort(self, failure: BaseException) -> None:
        """The block raised: roll back, and translate a database error if it was one."""
        await self._roll_back()
        translated = self._translate_error(failure)
        if translated is not None:
            raise translated from failure

    async def _write_outbox(self, recorded: Sequence[RecordedEvent]) -> None:
        if self._outbox_writer is None or not recorded:
            return
        records = self._outbox_writer.records_for(recorded)
        if records:
            await self._outbox_repository().insert_all(records)

    async def _roll_back(self) -> None:
        """Roll the transaction back, shielded from cancellation.

        The phase flips first, so nothing can use the unit of work while it is
        being rolled back. A failing rollback is logged and does not mask the
        error that caused it.
        """
        if self._phase is not UowPhase.ACTIVE:
            return
        self._phase = UowPhase.ROLLED_BACK
        try:
            await _shielded(self._rollback())
        except Exception:
            logger.exception("Rolling back %s failed", type(self).__name__)

    async def _release(self) -> None:
        """Forget tracked aggregates and let the backend free its resources."""
        self._identity_map.clear()
        try:
            await self._close()
        except Exception:
            logger.exception("Closing the resources of %s failed", type(self).__name__)
        self._session = None

    async def _dispatch(self, recorded: Sequence[RecordedEvent]) -> None:
        """Step 6: publish the committed events, isolating any failure.

        Only `Exception` is isolated. A cancellation still propagates, but the
        data is committed by then either way.
        """
        if self._event_publisher is None or not recorded:
            return
        events = [item.event for item in recorded]
        try:
            await self._event_publisher.publish_all(events)
        except Exception as error:
            logger.exception(
                "Publishing %d committed event(s) failed; the data is committed",
                len(events),
            )
            self._report_dispatch_error(error, events)

    def _report_dispatch_error(
        self, error: Exception, events: Sequence[DomainEvent]
    ) -> None:
        if self._on_dispatch_error is None:
            return
        try:
            self._on_dispatch_error(error, events)
        except Exception:
            logger.exception("The on_dispatch_error callback itself failed")

    # -- Backend hooks ------------------------------------------------------------------

    @abstractmethod
    async def _open(self) -> None:
        """Create or take the backend session, open the transaction, and set
        `self._session`. May be called once; must clean up after itself only
        through `_close`."""
        ...

    @abstractmethod
    async def _flush(self) -> None:
        """Write every tracked aggregate (new, changed, removed) to the database."""
        ...

    @abstractmethod
    async def _commit(self) -> None:
        """Commit the database transaction."""
        ...

    @abstractmethod
    async def _rollback(self) -> None:
        """Roll the database transaction back."""
        ...

    @abstractmethod
    async def _close(self) -> None:
        """Release what `_open` acquired. Must tolerate a half-opened state."""
        ...

    @abstractmethod
    def _outbox_repository(self) -> OutboxRepository:
        """The outbox storage bound to the open transaction."""
        ...

    def _translate_error(self, failure: BaseException) -> Exception | None:
        """Map a backend error to an application-level error, or `None` to keep it.

        Called for every failure that leaves the block or the commit sequence,
        while the backend session is still open. Cancellations and unknown
        errors must return `None` so they propagate unchanged.
        """
        return None

    async def _verify_closed(self) -> None:
        """Safety net after a successful commit sequence. The default does nothing.

        A backend can use it to detect a transaction that is somehow still open
        with writes in it, and fail loudly instead of losing them silently.
        """
        return None

    # -- Helpers ------------------------------------------------------------------------

    def _mark_rolled_back(self) -> None:
        """Let a backend record that it rolled the transaction back itself."""
        self._phase = UowPhase.ROLLED_BACK


async def _shielded(operation: Awaitable[None]) -> None:
    """Run `operation` to completion even if the awaiting task is cancelled.

    A rollback that is itself cancelled would leave the connection in an
    undefined state. The shield lets it finish, then the cancellation continues
    to propagate.
    """
    task = asyncio.ensure_future(operation)
    try:
        await asyncio.shield(task)
    except asyncio.CancelledError:
        await asyncio.wait({task})
        raise
