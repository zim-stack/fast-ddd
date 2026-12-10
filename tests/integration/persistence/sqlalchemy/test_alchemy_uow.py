"""AlchemyUnitOfWork against a real database: lifecycle, ownership, persistence."""

from collections.abc import Callable
from typing import Any

import pytest
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from fast_ddd.application.ports.exceptions import UnitOfWorkStateError
from fast_ddd.infrastructure.persistence.sqlalchemy.alchemy_uow import AlchemyUowFactory
from fast_ddd.infrastructure.persistence.uow_base import UowPhase
from tests.integration.persistence.sqlalchemy.app_models import AppUow, make_order
from tests.unit.infrastructure.persistence.sqlalchemy.models import OrderORM

type Read = Callable[[Any], Any]


async def customers(read: Read) -> dict[int, tuple[str, int]]:
    rows = await read(select(OrderORM.id, OrderORM.customer, OrderORM.version))
    return {row.id: (row.customer, row.version) for row in rows}


class TestCommitAndRollback:
    async def test_a_clean_exit_commits_new_aggregates(
        self, app_uow: AlchemyUowFactory[AppUow], read: Read
    ) -> None:
        async with app_uow() as uow:
            uow.orders.add(make_order(1, "ann"))

        assert await customers(read) == {1: ("ann", 1)}

    async def test_changes_to_loaded_aggregates_are_committed(
        self, app_uow: AlchemyUowFactory[AppUow], read: Read
    ) -> None:
        async with app_uow() as uow:
            uow.orders.add(make_order(1, "ann"))

        async with app_uow() as uow:
            order = await uow.orders.get_by_id(1)
            assert order is not None
            order.rename("bob")

        assert await customers(read) == {1: ("bob", 2)}

    async def test_changes_made_after_add_are_still_persisted(
        self, app_uow: AlchemyUowFactory[AppUow], read: Read
    ) -> None:
        # The stored form is built at flush time, from the aggregate's final state.
        async with app_uow() as uow:
            order = make_order(1, "ann")
            uow.orders.add(order)
            order.rename("final")

        assert await customers(read) == {1: ("final", 1)}

    async def test_an_exception_rolls_everything_back(
        self, app_uow: AlchemyUowFactory[AppUow], read: Read
    ) -> None:
        with pytest.raises(ValueError, match="abort"):
            async with app_uow() as uow:
                uow.orders.add(make_order(1))
                raise ValueError("abort")

        assert await customers(read) == {}

    async def test_a_read_only_block_writes_nothing(
        self, app_uow: AlchemyUowFactory[AppUow], read: Read
    ) -> None:
        async with app_uow() as uow:
            uow.orders.add(make_order(1, "ann"))

        async with app_uow() as uow:
            order = await uow.orders.get_by_id(1)
            assert order is not None  # loaded, not changed

        assert await customers(read) == {1: ("ann", 1)}  # no UPDATE, no version bump

    async def test_removing_an_aggregate_deletes_its_row(
        self, app_uow: AlchemyUowFactory[AppUow], read: Read
    ) -> None:
        async with app_uow() as uow:
            uow.orders.add(make_order(1))

        async with app_uow() as uow:
            order = await uow.orders.get_by_id(1)
            assert order is not None
            uow.orders.remove(order)

        assert await customers(read) == {}

    async def test_a_failure_during_the_commit_sequence_rolls_back(
        self, app_uow: AlchemyUowFactory[AppUow], read: Read
    ) -> None:
        # The second order violates an invariant, which surfaces at flush time.
        with pytest.raises(Exception, match="needs a customer"):
            async with app_uow() as uow:
                uow.orders.add(make_order(1, "ann"))
                uow.orders.add(make_order(2, ""))

        assert await customers(read) == {}

    async def test_phases_follow_the_transaction(
        self, app_uow: AlchemyUowFactory[AppUow]
    ) -> None:
        uow = app_uow()
        assert uow.phase is UowPhase.NEW

        async with uow:
            assert uow.phase is UowPhase.ACTIVE

        assert uow.phase is UowPhase.COMMITTED and uow.committed

        failing = app_uow()
        with pytest.raises(ValueError):
            async with failing:
                raise ValueError("x")

        assert failing.phase is UowPhase.ROLLED_BACK and failing.rolled_back


class TestSessionOwnership:
    async def test_the_session_lives_exactly_as_long_as_the_block(
        self, app_uow: AlchemyUowFactory[AppUow]
    ) -> None:
        uow = app_uow()

        async with uow:
            session = uow.session
            assert session.in_transaction()

        assert not session.in_transaction()
        with pytest.raises(UnitOfWorkStateError):
            _ = uow.session

    async def test_every_unit_of_work_gets_its_own_session(
        self, app_uow: AlchemyUowFactory[AppUow]
    ) -> None:
        async with app_uow() as first, app_uow() as second:
            assert first.session is not second.session

    async def test_a_borrowed_session_is_used_and_left_open(
        self, session_factory: async_sessionmaker[AsyncSession], read: Read
    ) -> None:
        async with session_factory() as session:
            uow = AppUow(session=session)
            async with uow:
                uow.orders.add(make_order(1, "ann"))

            assert (
                await session.execute(select(1))
            ).scalar_one() == 1  # still usable: not closed

        assert await customers(read) == {1: ("ann", 1)}

    async def test_a_borrowed_session_must_be_clean(
        self, session_factory: async_sessionmaker[AsyncSession]
    ) -> None:
        async with session_factory() as session:
            await session.execute(
                select(1)
            )  # autobegins a transaction the unit of work did not start
            uow = AppUow(session=session)

            with pytest.raises(UnitOfWorkStateError, match="clean session"):
                async with uow:
                    pass

            assert session.in_transaction()  # left exactly as it was found
            assert uow.phase is UowPhase.ROLLED_BACK

    async def test_the_flush_listener_is_removed_after_the_block(
        self, session_factory: async_sessionmaker[AsyncSession]
    ) -> None:
        async with session_factory() as session:
            uow = AppUow(session=session)
            async with uow:
                assert event.contains(
                    session.sync_session, "after_flush", uow._after_flush
                )

            assert not event.contains(
                session.sync_session, "after_flush", uow._after_flush
            )

    async def test_the_flush_flag_records_flushes_the_unit_of_work_did_not_start(
        self, app_uow: AlchemyUowFactory[AppUow]
    ) -> None:
        # After a flush the session forgets its pending changes (new/dirty/deleted
        # are empty), so the flag is the only trace that writes are uncommitted.
        async with app_uow() as uow:
            assert uow._flushed is False

            uow.session.add(OrderORM(id=5, customer="direct"))
            assert uow.session.new  # pending, not flushed yet
            await uow.session.flush()  # a flush that does not go through the unit of work

            assert not uow.session.new  # the session no longer knows about it ...
            assert uow._flushed is True  # ... but the flag does


class TestSingleUse:
    async def test_a_unit_of_work_cannot_be_reused(
        self, app_uow: AlchemyUowFactory[AppUow]
    ) -> None:
        uow = app_uow()
        async with uow:
            pass

        with pytest.raises(UnitOfWorkStateError, match="single-use"):
            async with uow:
                pass

    async def test_a_repository_cannot_be_used_after_its_block_ended(
        self, app_uow: AlchemyUowFactory[AppUow]
    ) -> None:
        async with app_uow() as uow:
            orders = uow.orders

        with pytest.raises(UnitOfWorkStateError):
            await orders.get_by_id(1)
        with pytest.raises(UnitOfWorkStateError):
            orders.add(make_order(1))
        with pytest.raises(UnitOfWorkStateError):
            orders.remove(make_order(1))

    async def test_a_repository_cannot_be_used_before_the_block(
        self, app_uow: AlchemyUowFactory[AppUow]
    ) -> None:
        orders = app_uow().orders

        with pytest.raises(UnitOfWorkStateError):
            await orders.get_by_id(1)
        with pytest.raises(UnitOfWorkStateError):
            orders.add(make_order(1))

    async def test_a_stale_repository_never_touches_the_database(
        self,
        app_uow: AlchemyUowFactory[AppUow],
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        async with app_uow() as uow:
            orders = uow.orders

        statements: list[str] = []
        engine = session_factory.kw["bind"].sync_engine
        listener = lambda _c, _cur, statement, *_rest: statements.append(
            statement
        )  # noqa: E731
        event.listen(engine, "before_cursor_execute", listener)
        try:
            with pytest.raises(UnitOfWorkStateError):
                await orders.get_by_id(1)
        finally:
            event.remove(engine, "before_cursor_execute", listener)

        assert statements == []

    async def test_sequential_transactions_use_one_factory(
        self, app_uow: AlchemyUowFactory[AppUow], read: Read
    ) -> None:
        async with app_uow() as uow:
            uow.orders.add(make_order(1, "ann"))

        async with app_uow() as uow:
            loaded = await uow.orders.get_by_id(1)
            assert loaded is not None and loaded.to_snapshot().customer == "ann"
            uow.orders.add(make_order(2, "bob"))

        assert set(await customers(read)) == {1, 2}


class SkippingCommitUow(AppUow):
    """A buggy subclass whose commit does nothing, to exercise the safety net."""

    async def _commit(self) -> None:
        return None


class TestSafetyNet:
    async def test_a_skipped_commit_is_detected_and_rolled_back(
        self, session_factory: async_sessionmaker[AsyncSession], read: Read
    ) -> None:
        uow = SkippingCommitUow(session_factory)

        with pytest.raises(
            UnitOfWorkStateError, match="exited without commit or rollback"
        ):
            async with uow:
                uow.orders.add(make_order(1))

        assert await customers(read) == {}  # nothing leaked into the database
        assert uow.phase is UowPhase.ROLLED_BACK

    async def test_a_transaction_left_open_without_writes_is_not_an_error(
        self, session_factory: async_sessionmaker[AsyncSession]
    ) -> None:
        uow = SkippingCommitUow(session_factory)

        async with uow:
            await uow.orders.get_by_id(1)  # a read only
