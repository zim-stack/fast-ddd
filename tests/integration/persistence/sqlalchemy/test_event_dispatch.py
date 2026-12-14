"""Committed domain events reach in-process subscribers, after the commit."""

from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from fast_ddd.domain.events import DomainEvent
from fast_ddd.infrastructure.persistence.sqlalchemy.alchemy_uow import AlchemyUowFactory
from tests.integration.persistence.sqlalchemy.app_models import (
    AppUow,
    OrderNoted,
    OrderPlaced,
    make_order,
)
from tests.unit.infrastructure.persistence.fake_uow import FakePublisher

type Read = Callable[[Any], Any]


def at(seconds: int) -> datetime:
    return datetime(2030, 1, 1, tzinfo=UTC) + timedelta(seconds=seconds)


def with_event(id_: int, seconds: int) -> Any:
    order = make_order(id_)
    order.record_event(OrderPlaced(order_id=id_, occurred_at=at(seconds)))
    return order


def order_ids(events: Sequence[DomainEvent]) -> list[int]:
    return [e.order_id for e in events if isinstance(e, OrderPlaced)]


class TestAfterCommit:
    async def test_events_are_published_once_after_the_commit(
        self, app_uow: AlchemyUowFactory[AppUow], publisher: FakePublisher
    ) -> None:
        async with app_uow() as uow:
            uow.orders.add(with_event(1, 1))

        assert [order_ids(batch) for batch in publisher.batches] == [[1]]

    async def test_subscribers_see_committed_data(
        self, session_factory: async_sessionmaker[AsyncSession]
    ) -> None:
        seen: list[bool] = []
        reader = AlchemyUowFactory(
            AppUow, session_factory
        )  # no publisher: no recursion

        class ReadingPublisher:
            async def publish_all(self, events: Sequence[DomainEvent]) -> None:
                async with reader() as uow:
                    seen.append(await uow.orders.get_by_id(1) is not None)

        factory = AlchemyUowFactory(
            AppUow, session_factory, event_publisher=ReadingPublisher()
        )

        async with factory() as uow:
            uow.orders.add(with_event(1, 1))

        assert seen == [True]  # the new transaction could already read the order

    async def test_nothing_is_published_for_a_rolled_back_transaction(
        self, app_uow: AlchemyUowFactory[AppUow], publisher: FakePublisher
    ) -> None:
        with pytest.raises(ValueError):
            async with app_uow() as uow:
                uow.orders.add(with_event(1, 1))
                raise ValueError("abort")

        assert publisher.batches == []

    async def test_nothing_is_published_when_no_event_was_recorded(
        self, app_uow: AlchemyUowFactory[AppUow], publisher: FakePublisher
    ) -> None:
        async with app_uow() as uow:
            uow.orders.add(make_order(1))

        assert publisher.batches == []

    async def test_internal_events_reach_in_process_subscribers_too(
        self, app_uow: AlchemyUowFactory[AppUow], publisher: FakePublisher
    ) -> None:
        order = make_order(1)
        order.record_event(OrderNoted(note="n"))

        async with app_uow() as uow:
            uow.orders.add(order)

        assert isinstance(
            publisher.batches[0][0], OrderNoted
        )  # not outbox-mapped, still published

    async def test_the_events_of_a_removed_aggregate_are_published(
        self, app_uow: AlchemyUowFactory[AppUow], publisher: FakePublisher
    ) -> None:
        async with app_uow() as uow:
            uow.orders.add(make_order(1))

        async with app_uow() as uow:
            order = await uow.orders.get_by_id(1)
            assert order is not None
            order.record_event(OrderPlaced(order_id=1))
            uow.orders.remove(order)

        assert [order_ids(batch) for batch in publisher.batches] == [[1]]


class TestOrdering:
    async def test_events_of_several_aggregates_are_merged_by_time(
        self, app_uow: AlchemyUowFactory[AppUow], publisher: FakePublisher
    ) -> None:
        async with app_uow() as uow:
            uow.orders.add(with_event(1, 30))  # registered first, but happened last
            uow.orders.add(with_event(2, 10))
            uow.orders.add(with_event(3, 20))

        assert order_ids(publisher.batches[0]) == [2, 3, 1]

    async def test_one_aggregates_events_keep_their_recorded_order(
        self, app_uow: AlchemyUowFactory[AppUow], publisher: FakePublisher
    ) -> None:
        order = make_order(1)
        order.record_event(OrderPlaced(order_id=101, occurred_at=at(5)))
        order.record_event(
            OrderPlaced(order_id=102, occurred_at=at(1))
        )  # clock stepped back
        other = with_event(2, 3)

        async with app_uow() as uow:
            uow.orders.add(order)
            uow.orders.add(other)

        assert order_ids(publisher.batches[0]) == [2, 101, 102]


class TestPublisherFailures:
    async def test_a_failing_publisher_does_not_fail_the_committed_use_case(
        self, session_factory: async_sessionmaker[AsyncSession], read: Read
    ) -> None:
        from sqlalchemy import select

        from tests.unit.infrastructure.persistence.sqlalchemy.models import OrderORM

        reported: list[Exception] = []
        factory = AlchemyUowFactory(
            AppUow,
            session_factory,
            event_publisher=FakePublisher([], error=RuntimeError("bus is down")),
            on_dispatch_error=lambda error, _events: reported.append(error),
        )

        async with factory() as uow:  # no exception reaches the caller
            uow.orders.add(with_event(1, 1))

        assert [r.id for r in await read(select(OrderORM.id))] == [
            1
        ]  # the data is committed
        assert [str(e) for e in reported] == ["bus is down"]
