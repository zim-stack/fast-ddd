"""The transactional outbox: written atomically with the aggregates, then relayed."""

from collections.abc import Callable
from typing import Any

import pytest
from sqlalchemy import select

from fast_ddd.application.ports.exceptions import DuplicateError, UnitOfWorkStateError
from fast_ddd.application.ports.outbox import OutboxRecord
from fast_ddd.application.ports.repository import UnsupportedCapabilityError
from fast_ddd.infrastructure.persistence.outbox import OutboxWriter
from fast_ddd.infrastructure.persistence.outbox_relay import relay_once
from fast_ddd.infrastructure.persistence.sqlalchemy import dialects
from fast_ddd.infrastructure.persistence.sqlalchemy.alchemy_uow import AlchemyUowFactory
from tests.integration.persistence.sqlalchemy.app_models import (
    AppUow,
    OrderNoted,
    OrderPlaced,
    OutboxORM,
    PlacedMapper,
    make_order,
    make_token,
)
from tests.unit.infrastructure.persistence.sqlalchemy.models import OrderORM

type Read = Callable[[Any], Any]


def placed(id_: int) -> Any:
    order = make_order(id_)
    order.record_event(OrderPlaced(order_id=id_))
    return order


async def outbox_rows(read: Read) -> list[Any]:
    return list(
        await read(
            select(
                OutboxORM.id,
                OutboxORM.event_type,
                OutboxORM.payload,
                OutboxORM.aggregate_type,
                OutboxORM.aggregate_id,
                OutboxORM.created_at,
                OutboxORM.dispatched_at,
            ).order_by(OutboxORM.created_at, OutboxORM.id)
        )
    )


class Collector:
    """An `OutboxPublisher` that remembers what it was asked to publish."""

    def __init__(self, fail_after: int | None = None) -> None:
        self.records: list[OutboxRecord] = []
        self._fail_after = fail_after

    async def publish(self, record: OutboxRecord) -> None:
        if self._fail_after is not None and len(self.records) >= self._fail_after:
            raise ConnectionError("broker down")
        self.records.append(record)


class TestWriting:
    async def test_an_event_is_written_with_the_aggregate(
        self, app_uow: AlchemyUowFactory[AppUow], read: Read
    ) -> None:
        async with app_uow() as uow:
            uow.orders.add(placed(1))

        (row,) = await outbox_rows(read)
        assert row.event_type == "order.placed.v1"
        assert row.payload == {"order_id": 1, "event_type": "order.placed.v1"}
        assert (row.aggregate_type, row.aggregate_id) == ("Order", "1")
        assert row.created_at is not None and row.dispatched_at is None

    async def test_an_internal_event_writes_nothing(
        self, app_uow: AlchemyUowFactory[AppUow], read: Read
    ) -> None:
        order = make_order(1)
        order.record_event(OrderNoted(note="internal"))

        async with app_uow() as uow:
            uow.orders.add(order)

        assert await outbox_rows(read) == []

    async def test_a_rollback_leaves_neither_the_aggregate_nor_its_event(
        self, app_uow: AlchemyUowFactory[AppUow], read: Read
    ) -> None:
        with pytest.raises(ValueError):
            async with app_uow() as uow:
                uow.orders.add(placed(1))
                raise ValueError("abort")

        assert await outbox_rows(read) == [] and await read(select(OrderORM.id)) == []

    async def test_a_failing_flush_leaves_no_event(
        self, app_uow: AlchemyUowFactory[AppUow], read: Read
    ) -> None:
        async with app_uow() as uow:
            uow.tokens.add(make_token("taken"))

        with pytest.raises(DuplicateError):
            async with app_uow() as uow:
                uow.orders.add(placed(1))
                uow.tokens.add(make_token("taken"))  # fails at flush

        assert await outbox_rows(read) == []
        assert await read(select(OrderORM.id)) == []

    async def test_events_of_several_aggregates_are_all_written(
        self, app_uow: AlchemyUowFactory[AppUow], read: Read
    ) -> None:
        async with app_uow() as uow:
            for i in (1, 2, 3):
                uow.orders.add(placed(i))

        assert sorted(r.aggregate_id for r in await outbox_rows(read)) == [
            "1",
            "2",
            "3",
        ]

    async def test_every_record_has_a_unique_id(
        self, app_uow: AlchemyUowFactory[AppUow], read: Read
    ) -> None:
        async with app_uow() as uow:
            for i in (1, 2):
                uow.orders.add(placed(i))

        ids = {r.id for r in await outbox_rows(read)}
        assert len(ids) == 2

    async def test_a_writer_without_a_model_fails_clearly_and_rolls_back(
        self, session_factory: Any, read: Read
    ) -> None:
        class NoModel(AppUow):
            outbox_orm_cls = None

        factory = AlchemyUowFactory(
            NoModel, session_factory, outbox_writer=OutboxWriter(PlacedMapper())
        )

        with pytest.raises(UnitOfWorkStateError, match="outbox_orm_cls"):
            async with factory() as uow:
                uow.orders.add(placed(1))

        assert await read(select(OrderORM.id)) == []

    async def test_without_a_writer_nothing_is_written(
        self, session_factory: Any, read: Read
    ) -> None:
        async with AppUow(session_factory) as uow:
            uow.orders.add(placed(1))

        assert await outbox_rows(read) == []


class TestRelay:
    async def seed(self, app_uow: AlchemyUowFactory[AppUow], count: int) -> None:
        for i in range(
            1, count + 1
        ):  # one transaction each: distinct, ordered created_at
            async with app_uow() as uow:
                uow.orders.add(placed(i))

    async def test_a_batch_is_published_oldest_first_and_marked_dispatched(
        self, app_uow: AlchemyUowFactory[AppUow], read: Read
    ) -> None:
        await self.seed(app_uow, 3)
        collector = Collector()

        assert await relay_once(app_uow, collector, batch_size=10) == 3

        assert [r.aggregate_id for r in collector.records] == ["1", "2", "3"]
        assert all(r.dispatched_at is not None for r in await outbox_rows(read))

    async def test_the_outbox_drains_in_batches(
        self, app_uow: AlchemyUowFactory[AppUow]
    ) -> None:
        await self.seed(app_uow, 5)
        collector = Collector()

        counts = [await relay_once(app_uow, collector, batch_size=2) for _ in range(4)]

        assert counts == [2, 2, 1, 0]
        assert [r.aggregate_id for r in collector.records] == ["1", "2", "3", "4", "5"]

    async def test_dispatched_records_are_not_published_again(
        self, app_uow: AlchemyUowFactory[AppUow]
    ) -> None:
        await self.seed(app_uow, 2)
        await relay_once(app_uow, Collector())

        again = Collector()
        assert await relay_once(app_uow, again) == 0 and again.records == []

    async def test_a_failing_publisher_leaves_the_whole_batch_undispatched(
        self, app_uow: AlchemyUowFactory[AppUow], read: Read
    ) -> None:
        await self.seed(app_uow, 3)

        with pytest.raises(ConnectionError):
            await relay_once(app_uow, Collector(fail_after=1), batch_size=3)

        assert all(
            r.dispatched_at is None for r in await outbox_rows(read)
        )  # retried as a whole

        retry = Collector()
        assert await relay_once(app_uow, retry, batch_size=3) == 3
        assert [r.aggregate_id for r in retry.records] == ["1", "2", "3"]

    async def test_a_relayed_record_carries_what_was_stored(
        self, app_uow: AlchemyUowFactory[AppUow]
    ) -> None:
        await self.seed(app_uow, 1)
        collector = Collector()

        await relay_once(app_uow, collector)

        (record,) = collector.records
        assert record.event_type == "order.placed.v1"
        assert record.payload["order_id"] == 1
        assert record.created_at is not None

    async def test_a_database_that_cannot_lock_safely_is_refused(
        self, app_uow: AlchemyUowFactory[AppUow], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        await self.seed(app_uow, 1)
        monkeypatch.setitem(
            dialects._REGISTRY, "sqlite", dialects.DialectCapabilities()
        )

        with pytest.raises(UnsupportedCapabilityError, match="SKIP LOCKED"):
            await relay_once(app_uow, Collector())


class TestOrderWithinATransaction:
    async def test_records_written_together_are_relayed_in_the_order_given(
        self, app_uow: AlchemyUowFactory[AppUow], read: Read
    ) -> None:
        # Many events in ONE transaction: timestamps alone would tie, and ties are
        # broken by a random id.
        async with app_uow() as uow:
            for i in range(1, 31):
                uow.orders.add(placed(i))

        collector = Collector()
        while await relay_once(app_uow, collector, batch_size=7):
            pass

        recorded = [int(r.aggregate_id or 0) for r in collector.records]
        assert recorded == sorted(recorded) and len(recorded) == 30
        stamps = [r.created_at for r in await outbox_rows(read)]
        assert (
            stamps == sorted(stamps) and len(set(stamps)) == 30
        )  # strictly increasing
