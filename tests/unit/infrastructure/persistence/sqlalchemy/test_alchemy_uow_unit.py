"""AlchemyUnitOfWork behavior that needs no database."""

from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm.exc import StaleDataError

from fast_ddd.application.ports.exceptions import ConcurrencyError, UnitOfWorkStateError
from fast_ddd.infrastructure.persistence.sqlalchemy.alchemy_uow import (
    AlchemyUnitOfWork,
    AlchemyUowFactory,
)
from fast_ddd.infrastructure.persistence.uow_identity_map import Entry, Status
from tests.unit.infrastructure.persistence.domain_models import Order, OrderSnapshot
from tests.unit.infrastructure.persistence.fake_uow import FakePublisher, ping_writer
from tests.unit.infrastructure.persistence.sqlalchemy.test_flush_order import (
    Root,  # any mapped class stands in for `outbox_orm_cls`
)


@pytest_asyncio.fixture
async def sessions() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine("sqlite+aiosqlite://")
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


class TestConstruction:
    def test_it_needs_a_session_source(self) -> None:
        with pytest.raises(TypeError, match="exactly one"):
            AlchemyUnitOfWork()

    async def test_it_refuses_two_session_sources(
        self, sessions: async_sessionmaker[AsyncSession]
    ) -> None:
        async with sessions() as session:
            with pytest.raises(TypeError, match="exactly one"):
                AlchemyUnitOfWork(sessions, session=session)

    async def test_constructing_does_not_open_a_session(
        self, sessions: async_sessionmaker[AsyncSession]
    ) -> None:
        uow = AlchemyUnitOfWork(sessions)

        with pytest.raises(UnitOfWorkStateError):
            _ = uow.session

    async def test_the_flush_order_defaults_to_the_schemas(
        self, sessions: async_sessionmaker[AsyncSession]
    ) -> None:
        assert tuple(AlchemyUnitOfWork(sessions).flush_order) == ()


class TestFlushedFlag:
    async def test_it_starts_false_and_is_set_by_the_after_flush_listener(
        self, sessions: async_sessionmaker[AsyncSession]
    ) -> None:
        uow = AlchemyUnitOfWork(sessions)
        assert uow._flushed is False

        uow._after_flush(None, None)

        assert uow._flushed is True


class TestOutboxAccess:
    async def test_the_outbox_needs_a_model(
        self, sessions: async_sessionmaker[AsyncSession]
    ) -> None:
        with pytest.raises(UnitOfWorkStateError, match="outbox_orm_cls"):
            _ = AlchemyUnitOfWork(sessions).outbox

    async def test_the_outbox_is_created_once_per_unit_of_work(
        self, sessions: async_sessionmaker[AsyncSession]
    ) -> None:
        class WithOutbox(AlchemyUnitOfWork):
            outbox_orm_cls = Root

        uow = WithOutbox(sessions)

        assert uow.outbox is uow.outbox


class TestErrorMapping:
    async def test_an_optimistic_lock_conflict_is_a_concurrency_error(
        self, sessions: async_sessionmaker[AsyncSession]
    ) -> None:
        conflict = StaleDataError("UPDATE expected 1 row, matched 0")

        result = AlchemyUnitOfWork(sessions)._translate_error(conflict)

        assert (
            isinstance(result, ConcurrencyError) and "Optimistic lock" in result.message
        )

    async def test_other_errors_are_not_translated(
        self, sessions: async_sessionmaker[AsyncSession]
    ) -> None:
        uow = AlchemyUnitOfWork(sessions)

        assert uow._translate_error(ValueError("business rule")) is None
        assert uow._translate_error(KeyboardInterrupt()) is None

    async def test_a_database_error_needs_a_live_session_to_know_its_dialect(
        self, sessions: async_sessionmaker[AsyncSession]
    ) -> None:
        with pytest.raises(UnitOfWorkStateError):
            AlchemyUnitOfWork(sessions)._translate_error(
                DBAPIError("x", {}, Exception())
            )


class TestEntryHelper:
    def test_an_entry_without_a_mapper_cannot_be_flushed(self) -> None:
        entry = Entry(
            Order(OrderSnapshot(id=1, customer="c")), None, None, Status.NEW, object
        )

        with pytest.raises(UnitOfWorkStateError, match="no mapper"):
            AlchemyUnitOfWork._mapper_of(entry)


class TestFactory:
    async def test_every_call_creates_a_fresh_unit_of_work(
        self, sessions: async_sessionmaker[AsyncSession]
    ) -> None:
        factory = AlchemyUowFactory(AlchemyUnitOfWork, sessions)

        first, second = factory(), factory()

        assert first is not second and type(first) is AlchemyUnitOfWork

    async def test_the_session_factory_and_collaborators_are_passed_on(
        self, sessions: async_sessionmaker[AsyncSession]
    ) -> None:
        publisher = FakePublisher([])
        writer = ping_writer()

        def report(_error: Exception, _events: object) -> None:
            return None

        factory = AlchemyUowFactory(
            AlchemyUnitOfWork,
            sessions,
            outbox_writer=writer,
            event_publisher=publisher,
            on_dispatch_error=report,
        )

        uow = factory()

        assert uow._session_factory is sessions
        assert uow._outbox_writer is writer
        assert uow._event_publisher is publisher
        assert uow._on_dispatch_error is report

    async def test_transaction_reads_as_intent_and_is_the_same_as_a_call(
        self, sessions: async_sessionmaker[AsyncSession]
    ) -> None:
        factory = AlchemyUowFactory(AlchemyUnitOfWork, sessions)

        assert type(factory.transaction()) is AlchemyUnitOfWork
        assert factory.transaction() is not factory.transaction()

    async def test_a_subclass_is_what_the_factory_builds(
        self, sessions: async_sessionmaker[AsyncSession]
    ) -> None:
        class MyUow(AlchemyUnitOfWork):
            pass

        assert isinstance(AlchemyUowFactory(MyUow, sessions)(), MyUow)
