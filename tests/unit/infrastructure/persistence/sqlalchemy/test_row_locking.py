"""get_by_id_for_update: refresh, dirty-check and error translation.

SQLite has no row locks, and SQLAlchemy silently drops `FOR UPDATE` when
compiling for it. These tests register SQLite as lock-capable so the
repository's own logic (refresh in place, refusing dirty aggregates, error
translation) runs for real. Actual locking behavior is checked against
PostgreSQL in test_postgresql.py.
"""

import pytest
from sqlalchemy.exc import DBAPIError

from fast_ddd.application.ports.repository import UnsupportedCapabilityError
from fast_ddd.infrastructure.persistence.exceptions import (
    LockNotAvailableError,
    StaleAggregateError,
)
from fast_ddd.infrastructure.persistence.sqlalchemy import dialects
from fast_ddd.infrastructure.persistence.sqlalchemy.dialects import DialectCapabilities

from ..domain_models import LineSnapshot, Order, OrderRenamed, OrderSnapshot
from .conftest import StubUow, save
from .models import OrderORM, OrderRepository


@pytest.fixture(autouse=True)
def sqlite_with_row_locks(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(
        dialects._REGISTRY,
        "sqlite",
        DialectCapabilities(
            row_locks=True,
            nowait=True,
            lock_not_available_sqlstates=frozenset({"55P03"}),
        ),
    )


def make_order(id_: int = 1, customer: str = "ann", *skus: str) -> Order:
    lines = tuple(LineSnapshot(id=i, sku=s, quantity=1) for i, s in enumerate(skus, 1))
    return Order(OrderSnapshot(id=id_, customer=customer, lines=lines))


async def seed(uow: StubUow) -> None:
    OrderRepository(uow).add(make_order(1, "ann", "a", "b"))
    await save(uow)


class FakeDriverError(Exception):
    def __init__(self, sqlstate: str) -> None:
        super().__init__("driver error")
        self.sqlstate = sqlstate


class TestLoading:
    async def test_an_untracked_aggregate_is_loaded_and_tracked(
        self, uow: StubUow
    ) -> None:
        await seed(uow)
        repo = OrderRepository(uow)

        locked = await repo.get_by_id_for_update(1)

        assert isinstance(locked, Order)
        assert await repo.get_by_id(1) is locked  # tracked like any loaded aggregate

    async def test_a_missing_aggregate_is_none(self, uow: StubUow) -> None:
        assert await OrderRepository(uow).get_by_id_for_update(99) is None

    async def test_a_removed_aggregate_is_none(self, uow: StubUow) -> None:
        await seed(uow)
        repo = OrderRepository(uow)
        order = await repo.get_by_id(1)
        assert order is not None
        repo.remove(order)

        assert await repo.get_by_id_for_update(1) is None


class TestRefreshingTrackedAggregates:
    async def test_a_tracked_aggregate_is_refreshed_in_place(
        self, uow: StubUow, open_uow
    ) -> None:
        await seed(uow)
        repo = OrderRepository(uow)
        mine = await repo.get_by_id(1)
        assert mine is not None
        async with open_uow() as other:
            theirs = await OrderRepository(other).get_by_id(1)
            assert theirs is not None
            theirs.rename("bob")
            theirs.add_line("c")
            await save(other)

        locked = await repo.get_by_id_for_update(1)

        assert locked is mine  # the SAME object, so every reference sees fresh data
        snapshot = mine.to_snapshot()
        assert snapshot.customer == "bob" and [l.sku for l in snapshot.lines] == [
            "a",
            "b",
            "c",
        ]

    async def test_the_refreshed_state_is_not_mistaken_for_a_change(
        self, uow: StubUow, open_uow
    ) -> None:
        await seed(uow)
        repo = OrderRepository(uow)
        await repo.get_by_id(1)
        async with open_uow() as other:
            other_order = await OrderRepository(other).get_by_id(1)
            assert other_order is not None
            other_order.rename("bob")
            await save(other)

        await repo.get_by_id_for_update(1)

        entry = uow.identity_map.get_entry(repo._scope, 1)
        assert entry is not None
        assert not uow.identity_map.has_changed(entry)

    async def test_pending_domain_events_survive_the_refresh(
        self, uow: StubUow, open_uow
    ) -> None:
        await seed(uow)
        repo = OrderRepository(uow)
        mine = await repo.get_by_id(1)
        assert mine is not None
        mine.record_event(OrderRenamed(order_id=1))  # an event with no state change
        async with open_uow() as other:
            other_order = await OrderRepository(other).get_by_id(1)
            assert other_order is not None
            other_order.rename("bob")
            await save(other)

        await repo.get_by_id_for_update(1)

        events = mine.pull_domain_events()
        assert len(events) == 1
        assert isinstance(events[0], OrderRenamed)
        assert events[0].order_id == 1

    async def test_changes_made_after_the_lock_are_written_without_a_conflict(
        self, uow: StubUow, open_uow
    ) -> None:
        # The point of locking: refresh first, then change, and no stale write.
        await seed(uow)
        repo = OrderRepository(uow)
        await repo.get_by_id(1)
        async with open_uow() as other:
            other_order = await OrderRepository(other).get_by_id(1)
            assert other_order is not None
            other_order.rename("bob")
            await save(other)

        locked = await repo.get_by_id_for_update(1)
        assert locked is not None
        locked.lines[0].change_quantity(5)
        await save(uow)  # would raise StaleDataError on the stale version

        async with open_uow() as check:
            final = await OrderRepository(check).get_by_id(1)
        assert final is not None
        snapshot = final.to_snapshot()
        assert snapshot.customer == "bob" and snapshot.lines[0].quantity == 5

    async def test_the_stored_object_is_reused(self, uow: StubUow) -> None:
        await seed(uow)
        repo = OrderRepository(uow)
        await repo.get_by_id(1)
        entry = uow.identity_map.get_entry(repo._scope, 1)
        assert entry is not None
        orm_before = entry.orm

        await repo.get_by_id_for_update(1)

        assert entry.orm is orm_before and isinstance(entry.orm, OrderORM)


class TestRefusals:
    async def test_a_tracked_aggregate_with_unsaved_changes_is_refused(
        self, uow: StubUow
    ) -> None:
        await seed(uow)
        repo = OrderRepository(uow)
        mine = await repo.get_by_id(1)
        assert mine is not None
        mine.rename("bob")

        with pytest.raises(StaleAggregateError, match="has unsaved changes"):
            await repo.get_by_id_for_update(1)

        assert mine.to_snapshot().customer == "bob"  # the edit was not discarded

    async def test_a_new_aggregate_has_nothing_to_lock(self, uow: StubUow) -> None:
        repo = OrderRepository(uow)
        repo.add(make_order(5, "ann"))

        with pytest.raises(StaleAggregateError, match="no stored row to lock"):
            await repo.get_by_id_for_update(5)

    async def test_nowait_needs_a_database_that_supports_it(
        self, uow: StubUow, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setitem(
            dialects._REGISTRY, "sqlite", DialectCapabilities(row_locks=True)
        )

        with pytest.raises(UnsupportedCapabilityError, match="NOWAIT"):
            await OrderRepository(uow).get_by_id_for_update(1, nowait=True)


class TestErrorTranslation:
    async def test_a_lock_conflict_becomes_lock_not_available(
        self, uow: StubUow, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async def fail(*_a: object, **_k: object) -> None:
            raise DBAPIError("SELECT ...", {}, FakeDriverError("55P03"))

        monkeypatch.setattr(uow.session, "execute", fail)

        with pytest.raises(LockNotAvailableError) as info:
            await OrderRepository(uow).get_by_id_for_update(1, nowait=True)

        assert isinstance(info.value.__cause__, DBAPIError)  # the driver error is kept

    async def test_other_database_errors_are_not_swallowed(
        self, uow: StubUow, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async def fail(*_a: object, **_k: object) -> None:
            raise DBAPIError("SELECT ...", {}, FakeDriverError("23505"))

        monkeypatch.setattr(uow.session, "execute", fail)

        with pytest.raises(DBAPIError):
            await OrderRepository(uow).get_by_id_for_update(1)
