# Unit of work

Every example so far wrapped its work in `async with uows() as uow:`. That block is
a **unit of work**: one business transaction. Everything you do inside it either
all happens or none of it does.

In this chapter we write a real use case (placing an order), see what the block
does when it ends, and learn what happens when something goes wrong.

## A use case

A use case lives in the application layer. It asks for a unit of work, loads what
it needs, tells the aggregates what to do, and leaves. Create
`shop/application/place_order.py`:

```python title="shop/application/place_order.py"
from dataclasses import dataclass
from uuid import UUID

from {{ import_name }}.application.ports.uow import UnitOfWorkFactory

from shop.application.ports import ShopUow
from shop.domain.order import OrderError


@dataclass(frozen=True)
class PlaceOrder:
    order_id: UUID


class PlaceOrderHandler:
    def __init__(self, uow_factory: UnitOfWorkFactory[ShopUow]) -> None:
        self._uow_factory = uow_factory

    async def __call__(self, command: PlaceOrder) -> None:
        async with self._uow_factory() as uow:
            order = await uow.orders.get_by_id(command.order_id)
            if order is None:
                raise OrderError(f"there is no order {command.order_id}")
            order.place()
```

Look at what is **missing**: no `commit()`, no `save()`, no `rollback()`. The
handler changes the order, and leaving the block does the rest. The handler also
depends only on the ports (`ShopUow` and a factory that creates it), never on
SQLAlchemy.

## What happens when the block ends

When the block ends **normally**, the unit of work runs a fixed sequence:

1. It collects the domain events that the aggregates recorded.
2. It writes the changes to the database (new orders, changed orders, removed
   orders), in an order that respects foreign keys.
3. It writes the outbox records, if you switched the outbox on (an advanced
   feature, see [Use the transactional outbox](../how-to/use-the-outbox.md)).
4. It commits the transaction.
5. It releases the database session.
6. **Only now** does it publish the domain events.

When the block ends with an **exception**, it rolls the transaction back,
discards the events, and lets the exception continue. There is exactly one way to
abort: raise. There is deliberately no public `commit()` or `rollback()` to call.

## Try it

Save this as `scripts/try_unit_of_work.py`. It places an order, then tries to
place one that is empty:

```python title="scripts/try_unit_of_work.py"
import asyncio
from collections.abc import Sequence
from uuid import uuid4

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from {{ import_name }}.domain.events import DomainEvent
from {{ import_name }}.infrastructure.persistence.sqlalchemy.alchemy_uow import AlchemyUowFactory

from shop.application.place_order import PlaceOrder, PlaceOrderHandler
from shop.domain.order import Money, Order, OrderError
from shop.infrastructure.orm import Base
from shop.infrastructure.uow import AlchemyShopUow


class PrintingPublisher:
    async def publish_all(self, events: Sequence[DomainEvent]) -> None:
        print("published:", [type(event).__name__ for event in events])


async def main() -> None:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    uows = AlchemyUowFactory(
        AlchemyShopUow,
        async_sessionmaker(engine, expire_on_commit=False),
        event_publisher=PrintingPublisher(),
    )

    good = Order.create(customer_id=uuid4())
    good.add_line("book", 1, Money(1500, "EUR"))
    empty = Order.create(customer_id=uuid4())
    async with uows() as uow:
        uow.orders.add(good)
        uow.orders.add(empty)

    place = PlaceOrderHandler(uows)
    await place(PlaceOrder(good.id))
    try:
        await place(PlaceOrder(empty.id))
    except OrderError as error:
        print("refused:", error)

    async with uows() as uow:
        for order in (good, empty):
            stored = await uow.orders.get_by_id(order.id)
            assert stored is not None
            print(stored.status.value)
    await engine.dispose()


asyncio.run(main())
```

```text
published: ['OrderPlaced']
refused: cannot place an empty order
placed
draft
```

The first order was placed and its event published. The second was refused by the
aggregate's rule, so the unit of work rolled back: it is still a draft and
nothing was published for it.

## One transaction per unit of work

A unit of work is **single-use**. After its block ends it is finished, and
entering it again is an error:

<!-- docs-test: skip -->
```python
uow = uows()
async with uow:
    ...
async with uow:  # raises UnitOfWorkStateError: the unit of work is single-use
    ...
```

When you need another transaction, ask the factory for another unit of work. That
is cheap: nothing is opened until you enter the block. A unit of work **owns its
database session**. It opens one when the block starts and closes it when the
block ends, so nobody else can have started work on it.

That has one consequence you have already met: a repository is created *inside*
the block (the `cached_property` in `AlchemyShopUow`), because the session exists
only there. A repository you kept and use after the block ended raises
`UnitOfWorkStateError` instead of quietly starting a new transaction.

[Why a unit of work is single-use](../faq/why-single-use-unit-of-work.md) explains
the reasoning.

## Events are published after the commit

The factory in the script was given an `event_publisher`. After a successful
commit, the unit of work hands it the events that the aggregates recorded. A
publisher is anything with an `async publish_all(events)` method; an existing
event bus usually fits as it is.

Two properties matter, and the tests below pin them down:

- **Subscribers see committed data.** The events are published after the commit,
  so a handler that reads the database finds the change.
- **A failing subscriber cannot undo the use case.** By then the data is
  committed. If publishing raises, the error is logged and reported to an optional
  `on_dispatch_error` callback, but it does not propagate.

## When two people edit at once

Remember the `version` column from chapter 4. Suppose two requests load the same
order, and both change it. The first to finish wins. The second finds that the
order has changed since it read it, and fails with `ConcurrencyError` instead of
overwriting the first change. The error is *retryable*: running the use case again
loads fresh data. The version covers the whole aggregate, so adding a line in one
request and a different line in another also conflicts.

## Test it

Add `tests/test_unit_of_work.py`:

```python title="tests/test_unit_of_work.py"
from collections.abc import Sequence
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from {{ import_name }}.application.ports.exceptions import (
    ConcurrencyError,
    UnitOfWorkStateError,
)
from {{ import_name }}.domain.events import DomainEvent
from {{ import_name }}.infrastructure.persistence.sqlalchemy.alchemy_uow import AlchemyUowFactory

from shop.application.place_order import PlaceOrder, PlaceOrderHandler
from shop.domain.order import Money, Order, OrderError, OrderPlaced, OrderStatus
from shop.infrastructure.uow import AlchemyShopUow


class RecordingPublisher:
    def __init__(self) -> None:
        self.events: list[DomainEvent] = []

    async def publish_all(self, events: Sequence[DomainEvent]) -> None:
        self.events.extend(events)


def order_with_a_line() -> Order:
    order = Order.create(customer_id=uuid4())
    order.add_line("book", 1, Money(1500, "EUR"))
    return order


async def store(uows: AlchemyUowFactory[AlchemyShopUow], order: Order) -> None:
    async with uows() as uow:
        uow.orders.add(order)


async def test_placing_an_order_is_saved_and_announced(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    publisher = RecordingPublisher()
    uows = AlchemyUowFactory(AlchemyShopUow, session_factory, event_publisher=publisher)
    order = order_with_a_line()
    await store(uows, order)

    await PlaceOrderHandler(uows)(PlaceOrder(order.id))

    async with uows() as uow:
        stored = await uow.orders.get_by_id(order.id)
        assert stored is not None and stored.status is OrderStatus.PLACED
    assert [type(e) for e in publisher.events] == [OrderPlaced]


async def test_a_refused_order_changes_nothing_and_announces_nothing(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    publisher = RecordingPublisher()
    uows = AlchemyUowFactory(AlchemyShopUow, session_factory, event_publisher=publisher)
    empty = Order.create(customer_id=uuid4())
    await store(uows, empty)

    with pytest.raises(OrderError, match="empty order"):
        await PlaceOrderHandler(uows)(PlaceOrder(empty.id))

    async with uows() as uow:
        stored = await uow.orders.get_by_id(empty.id)
        assert stored is not None and stored.status is OrderStatus.DRAFT
    assert publisher.events == []


async def test_subscribers_see_committed_data(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    reader = AlchemyUowFactory(AlchemyShopUow, session_factory)  # no publisher
    seen: list[OrderStatus] = []

    class CheckingPublisher:
        async def publish_all(self, events: Sequence[DomainEvent]) -> None:
            for event in events:
                if isinstance(event, OrderPlaced):
                    async with reader() as uow:  # a NEW transaction
                        order = await uow.orders.get_by_id(event.order_id)
                        assert order is not None
                        seen.append(order.status)

    uows = AlchemyUowFactory(
        AlchemyShopUow, session_factory, event_publisher=CheckingPublisher()
    )
    order = order_with_a_line()
    await store(uows, order)

    await PlaceOrderHandler(uows)(PlaceOrder(order.id))

    assert seen == [OrderStatus.PLACED]  # the change was already visible


async def test_a_failing_subscriber_does_not_fail_the_use_case(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    class BrokenPublisher:
        async def publish_all(self, events: Sequence[DomainEvent]) -> None:
            raise ConnectionError("the bus is down")

    reported: list[Exception] = []
    uows = AlchemyUowFactory(
        AlchemyShopUow,
        session_factory,
        event_publisher=BrokenPublisher(),
        on_dispatch_error=lambda error, events: reported.append(error),
    )
    order = order_with_a_line()
    await store(uows, order)

    await PlaceOrderHandler(uows)(PlaceOrder(order.id))  # no exception

    assert [str(error) for error in reported] == ["the bus is down"]


async def test_a_unit_of_work_cannot_be_used_twice(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    uow = AlchemyUowFactory(AlchemyShopUow, session_factory)()
    async with uow:
        pass

    with pytest.raises(UnitOfWorkStateError, match="single-use"):
        async with uow:
            pass


async def test_a_repository_cannot_outlive_its_transaction(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    uows = AlchemyUowFactory(AlchemyShopUow, session_factory)
    async with uows() as uow:
        orders = uow.orders

    with pytest.raises(UnitOfWorkStateError):
        await orders.get_by_id(uuid4())


async def test_two_edits_of_one_order_conflict(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    uows = AlchemyUowFactory(AlchemyShopUow, session_factory)
    order = order_with_a_line()
    await store(uows, order)

    with pytest.raises(ConcurrencyError):
        async with uows() as first:
            mine = await first.orders.get_by_id(order.id)
            assert mine is not None
            async with uows() as second:  # reads the same version, finishes first
                theirs = await second.orders.get_by_id(order.id)
                assert theirs is not None
                theirs.add_line("pen", 1, Money(250, "EUR"))
            mine.add_line("mug", 1, Money(900, "EUR"))  # based on a stale read
```

## Recap

- A **unit of work** is one business transaction. Leaving the block normally
  commits; raising rolls back.
- There is no `commit()` or `rollback()` to call: the block decides.
- It is **single-use**. Use a factory when you need another transaction.
- It **owns its session**, so repositories are created inside the block and cannot
  be used after it.
- Domain events are published **after** the commit, and a failing subscriber
  cannot undo the use case.
- Concurrent edits are detected with a version number and raise a retryable
  `ConcurrencyError`.

Next: [Testing](testing.md). We have written tests all along; now we organise
them, and learn how to test use cases without a database at all.
