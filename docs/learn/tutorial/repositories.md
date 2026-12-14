# Repositories

The mapper translates one order. A **repository** is what the rest of your
application talks to: it behaves like a collection of orders ("get the order with
this id", "add this order", "find this customer's orders") and hides where the
orders are actually kept.

In this chapter we define what the application may ask for, implement it on top of
the database, and try it.

## What the application may ask for: a port

The application layer should not know that SQLAlchemy exists. So we start with an
**interface** (a *port*) that says what it needs. Create `shop/application/ports.py`:

```python title="shop/application/ports.py"
from abc import ABC, abstractmethod
from uuid import UUID

from {{ import_name }}.application.ports.repository import Repository
from {{ import_name }}.application.ports.uow import UnitOfWork

from shop.domain.order import Order


class OrderRepository(Repository[Order], ABC):
    @abstractmethod
    async def get_by_customer(self, customer_id: UUID) -> list[Order]: ...


class ShopUow(UnitOfWork, ABC):
    @property
    @abstractmethod
    def orders(self) -> OrderRepository: ...
```

`Repository[Order]` already promises `get_by_id`, `add` and `remove`. Our port adds
the one query this application needs, `get_by_customer`. `ShopUow` is the second
port: for now, read it as "the thing that gives you the order repository". The
next chapter explains it.

## How it is done: an adapter

Now the implementation (the *adapter*) that uses the tables and the mapper from
the last chapter. Create `shop/infrastructure/repositories.py`:

```python title="shop/infrastructure/repositories.py"
from uuid import UUID

from sqlalchemy.orm import selectinload

from {{ import_name }}.infrastructure.persistence.sqlalchemy.alchemy_repository import (
    AlchemyRepository,
)

from shop.application.ports import OrderRepository
from shop.domain.order import Order
from shop.infrastructure.mappers import OrderMapper
from shop.infrastructure.orm import OrderORM


class AlchemyOrderRepository(AlchemyRepository[Order, OrderORM], OrderRepository):
    mapper_cls = OrderMapper
    load_options = (selectinload(OrderORM.lines),)

    async def get_by_customer(self, customer_id: UUID) -> list[Order]:
        stmt = self._select().where(OrderORM.customer_id == customer_id)
        return await self._fetch_all(stmt)
```

That is the whole repository. Reading it line by line:

- `AlchemyRepository[Order, OrderORM]` names the aggregate and its table class. The
  id type defaults to `UUID`, matching `UuidPrimaryKey`.
- `mapper_cls = OrderMapper` says how to translate. The repository creates the
  mapper itself.
- `load_options` are SQLAlchemy loader options applied to every query. Our `lines`
  relationship is `lazy="raise"`, so we ask for the lines to be loaded together
  with each order (`selectinload` does it in one extra query).
- `get_by_customer` builds a query with `_select()` and runs it with
  `_fetch_all()`. These two helpers are meant for subclasses: they route every row
  through the repository's tracking, so you cannot accidentally return an order the
  unit of work does not know about.

## Handing out the repository

A repository works **inside a unit of work**, which supplies its database session.
The smallest unit of work that provides our repository is this. Create
`shop/infrastructure/uow.py`:

```python title="shop/infrastructure/uow.py"
from functools import cached_property

from {{ import_name }}.infrastructure.persistence.sqlalchemy.alchemy_uow import (
    AlchemyUnitOfWork,
)

from shop.application.ports import ShopUow
from shop.infrastructure.repositories import AlchemyOrderRepository


class AlchemyShopUow(ShopUow, AlchemyUnitOfWork):
    @cached_property
    def orders(self) -> AlchemyOrderRepository:
        return AlchemyOrderRepository(self)
```

`cached_property` creates the repository the first time it is used and keeps it for
the rest of the transaction. It is created *lazily* for a reason that chapter 6
makes clear.

## Try it

Save this as `scripts/try_repository.py` and run it from the project root. It
stores an order, then reads it back in a second transaction:

```python title="scripts/try_repository.py"
import asyncio
from uuid import uuid4

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from {{ import_name }}.infrastructure.persistence.sqlalchemy.alchemy_uow import AlchemyUowFactory

from shop.domain.order import Money, Order
from shop.infrastructure.orm import Base
from shop.infrastructure.uow import AlchemyShopUow


async def main() -> None:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    uows = AlchemyUowFactory(
        AlchemyShopUow, async_sessionmaker(engine, expire_on_commit=False)
    )

    customer = uuid4()
    order = Order.create(customer_id=customer)
    order.add_line("book", 2, Money(1500, "EUR"))

    async with uows() as uow:
        uow.orders.add(order)
    print("stored")

    async with uows() as uow:
        loaded = await uow.orders.get_by_id(order.id)
        assert loaded is not None
        print("total:", loaded.total.amount)
        print("same object twice:", loaded is await uow.orders.get_by_id(order.id))
        found = await uow.orders.get_by_customer(customer)
        print("found by customer:", len(found), found[0] is loaded)

    await engine.dispose()


asyncio.run(main())
```

```text
stored
total: 3000
same object twice: True
found by customer: 1 True
```

Three things are worth noticing. The order survived the trip through the database.
Asking for the same order twice returns **the same Python object**, not two copies.
And the order found by the customer query is that same object too: inside one
transaction, one order is one object.

## Test it

The tests need a database. We give each test a fresh SQLite file; put this in
`tests/conftest.py` so the next chapters can reuse it:

```python title="tests/conftest.py"
from collections.abc import AsyncIterator
from pathlib import Path

import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from shop.infrastructure.orm import Base


@pytest_asyncio.fixture
async def session_factory(
    tmp_path: Path,
) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'shop.db'}")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()
```

!!! note "Why `expire_on_commit=False`?"
    By default SQLAlchemy discards loaded data when a transaction commits. The
    unit of work needs to keep working after the commit (it publishes events and
    cleans up), so create your session factory with `expire_on_commit=False`.

Now the tests, in `tests/test_repository.py`:

```python title="tests/test_repository.py"
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from {{ import_name }}.infrastructure.persistence.sqlalchemy.alchemy_uow import AlchemyUowFactory

from shop.domain.order import Money, Order
from shop.infrastructure.orm import OrderORM
from shop.infrastructure.uow import AlchemyShopUow


def make_order(customer_id: UUID | None = None) -> Order:
    order = Order.create(customer_id=customer_id or uuid4())
    order.add_line("book", 2, Money(1500, "EUR"))
    return order


async def test_an_order_can_be_stored_and_loaded(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    uows = AlchemyUowFactory(AlchemyShopUow, session_factory)
    order = make_order()

    async with uows() as uow:
        uow.orders.add(order)

    async with uows() as uow:
        loaded = await uow.orders.get_by_id(order.id)

    assert loaded is not None
    assert loaded.to_snapshot() == order.to_snapshot()


async def test_an_unknown_order_is_none(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    uows = AlchemyUowFactory(AlchemyShopUow, session_factory)

    async with uows() as uow:
        assert await uow.orders.get_by_id(uuid4()) is None


async def test_orders_can_be_found_by_customer(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    uows = AlchemyUowFactory(AlchemyShopUow, session_factory)
    ann, bob = uuid4(), uuid4()

    async with uows() as uow:
        uow.orders.add(make_order(ann))
        uow.orders.add(make_order(ann))
        uow.orders.add(make_order(bob))

    async with uows() as uow:
        assert len(await uow.orders.get_by_customer(ann)) == 2
        assert len(await uow.orders.get_by_customer(bob)) == 1


async def test_a_removed_order_is_gone(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    uows = AlchemyUowFactory(AlchemyShopUow, session_factory)
    order = make_order()
    async with uows() as uow:
        uow.orders.add(order)

    async with uows() as uow:
        stored = await uow.orders.get_by_id(order.id)
        assert stored is not None
        uow.orders.remove(stored)

    async with uows() as uow:
        assert await uow.orders.get_by_id(order.id) is None


async def stored_version(
    session_factory: async_sessionmaker[AsyncSession], order: Order
) -> int:
    async with session_factory() as session:
        stmt = select(OrderORM.version).where(OrderORM.id == order.id)
        return (await session.execute(stmt)).scalar_one()


async def test_only_changed_orders_are_written(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    uows = AlchemyUowFactory(AlchemyShopUow, session_factory)
    order = make_order()
    async with uows() as uow:
        uow.orders.add(order)
    assert await stored_version(session_factory, order) == 1

    async with uows() as uow:  # loaded, looked at, not changed
        await uow.orders.get_by_id(order.id)
    assert await stored_version(session_factory, order) == 1  # no write at all

    async with uows() as uow:  # loaded and changed
        stored = await uow.orders.get_by_id(order.id)
        assert stored is not None
        stored.add_line("pen", 1, Money(250, "EUR"))
    assert await stored_version(session_factory, order) == 2
```

Notice what the tests did **not** do: they never told the repository to save the
changes. Loading an order is enough for the unit of work to watch it.

## What the repository did for you

Behind these few lines the library did more than a plain "select and insert":

- **One object per order** inside a transaction (you saw `loaded is again`).
- **Change detection.** It remembers each loaded order's snapshot and writes only
  the orders whose snapshot changed. Reading is free: no write, no version bump.
- **A version number on every write**, covering the whole aggregate (lines
  included), so conflicting edits are detected. Chapter 6 shows it.

[Persistence](../concepts/persistence.md) explains how these fit together.

## Recap

- A **port** says what the application needs; an **adapter** implements it. The
  application depends only on the port.
- `AlchemyRepository` needs three things from you: the aggregate and table class,
  a mapper, and the loader options your tables need.
- Custom queries are built with `_select()` and run with `_fetch_one()` /
  `_fetch_all()`.
- Repositories hand out tracked aggregates; you never "save" a changed one.

Next: [Unit of work](unit-of-work.md). We have been writing `async with uows() as
uow:` without explaining it.
