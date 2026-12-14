# Testing

We have written tests in every chapter. This one steps back: what to test where,
how to test a use case **without a database**, and how to make sure the fake you
test with behaves like the real thing.

## What to test where

| Kind of test | What it checks | Needs a database? | Chapter |
|---|---|---|---|
| **Domain** | Aggregates, rules, events | No | 1-3 |
| **Mapper** | A row and an aggregate translate without loss | No | 4 |
| **Use case** | An application service does the right thing | No, with a fake | this one |
| **Contract** | The fake and the real repository agree | Yes | this one |
| **Integration** | The real stack works: queries, transactions, conflicts | Yes | 5-6 |

Most of your tests should be the cheap ones at the top. The database tests at the
bottom are fewer and check what only a database can: real queries, real
transactions, real conflicts.

## A fake repository and a fake unit of work

Use cases ask a unit of work for repositories. In a test we can give them an
in-memory repository instead. The library ships `InMemoryRepository`; we add the
one query our port needs, and wrap it in a small unit of work. Create
`tests/fakes.py`:

```python title="tests/fakes.py"
from types import TracebackType
from typing import Self
from uuid import UUID

from {{ import_name }}.infrastructure.persistence.testing import InMemoryRepository

from shop.application.ports import OrderRepository, ShopUow
from shop.domain.order import Order


class InMemoryOrders(InMemoryRepository[Order], OrderRepository):
    async def get_by_customer(self, customer_id: UUID) -> list[Order]:
        return [
            self._load(snapshot)
            for snapshot in self._stored_snapshots()
            if snapshot.customer_id == customer_id
        ]


class FakeShopUow(ShopUow):
    """A reusable stand-in for the unit of work, with no database behind it."""

    def __init__(self) -> None:
        self._orders = InMemoryOrders()

    @property
    def orders(self) -> InMemoryOrders:
        return self._orders

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if exc is None:
            self._orders.commit()
        else:
            self._orders.rollback()

    def assert_in_transaction(self) -> None: ...
```

`InMemoryRepository` behaves like the real thing inside one transaction: it hands
out the same object for the same id, writes only when you commit, and drops
everything on rollback. The fake unit of work commits when the block ends normally
and rolls back when it raises, which is exactly what the real one does.

## Test a use case without a database

Create `tests/test_place_order.py`:

```python title="tests/test_place_order.py"
from uuid import uuid4

import pytest

from shop.application.place_order import PlaceOrder, PlaceOrderHandler
from shop.domain.order import Money, Order, OrderError, OrderStatus

from tests.fakes import FakeShopUow


def order_with_a_line() -> Order:
    order = Order.create(customer_id=uuid4())
    order.add_line("book", 1, Money(1500, "EUR"))
    return order


async def test_an_order_is_placed() -> None:
    uow = FakeShopUow()
    order = order_with_a_line()
    uow.orders.seed(order)  # as if it had been saved earlier

    await PlaceOrderHandler(lambda: uow)(PlaceOrder(order.id))

    assert uow.orders.snapshots[order.id].status is OrderStatus.PLACED


async def test_an_empty_order_is_refused_and_stays_a_draft() -> None:
    uow = FakeShopUow()
    empty = Order.create(customer_id=uuid4())
    uow.orders.seed(empty)

    with pytest.raises(OrderError, match="empty order"):
        await PlaceOrderHandler(lambda: uow)(PlaceOrder(empty.id))

    assert uow.orders.snapshots[empty.id].status is OrderStatus.DRAFT


async def test_an_unknown_order_is_reported() -> None:
    with pytest.raises(OrderError, match="there is no order"):
        await PlaceOrderHandler(lambda: FakeShopUow())(PlaceOrder(uuid4()))
```

`lambda: uow` is a valid factory: anything that returns a unit of work when called.
These tests touch no database, so they run in a few milliseconds each.

## Keep the fake honest: a contract test

A fake is a second implementation of your repository, and it can drift: the day the
real one learns something the fake does not, your fast tests start passing for the
wrong reasons. A **contract test** prevents that by running the *same* test against
both. Add this fixture to `tests/conftest.py`:

```python title="tests/conftest.py"
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from {{ import_name }}.application.ports.uow import UnitOfWorkFactory
from {{ import_name }}.infrastructure.persistence.sqlalchemy.alchemy_uow import AlchemyUowFactory

from shop.application.ports import ShopUow
from shop.infrastructure.uow import AlchemyShopUow

from tests.fakes import FakeShopUow


@pytest.fixture(params=["in-memory", "sqlite"])
def uows(
    request: pytest.FixtureRequest,
    session_factory: async_sessionmaker[AsyncSession],
) -> UnitOfWorkFactory[ShopUow]:
    """Every test that asks for `uows` runs twice: against the fake and the real one."""
    if request.param == "in-memory":
        fake = FakeShopUow()
        return lambda: fake
    return AlchemyUowFactory(AlchemyShopUow, session_factory)
```

Now write tests against `uows` only. They cannot tell which one they got, so both
must behave the same. Create `tests/test_contract.py`:

```python title="tests/test_contract.py"
from uuid import UUID, uuid4

from {{ import_name }}.application.ports.uow import UnitOfWorkFactory

from shop.application.ports import ShopUow
from shop.domain.order import Money, Order, OrderStatus


def order_for(customer_id: UUID) -> Order:
    order = Order.create(customer_id=customer_id)
    order.add_line("book", 1, Money(1500, "EUR"))
    return order


async def test_orders_are_found_by_customer(uows: UnitOfWorkFactory[ShopUow]) -> None:
    ann, bob = uuid4(), uuid4()
    async with uows() as uow:
        uow.orders.add(order_for(ann))
        uow.orders.add(order_for(ann))
        uow.orders.add(order_for(bob))

    async with uows() as uow:
        assert len(await uow.orders.get_by_customer(ann)) == 2
        assert len(await uow.orders.get_by_customer(bob)) == 1


async def test_a_removed_order_is_gone(uows: UnitOfWorkFactory[ShopUow]) -> None:
    order = order_for(uuid4())
    async with uows() as uow:
        uow.orders.add(order)

    async with uows() as uow:
        stored = await uow.orders.get_by_id(order.id)
        assert stored is not None
        uow.orders.remove(stored)

    async with uows() as uow:
        assert await uow.orders.get_by_id(order.id) is None


async def test_a_change_is_kept_only_when_the_block_succeeds(
    uows: UnitOfWorkFactory[ShopUow],
) -> None:
    order = order_for(uuid4())
    async with uows() as uow:
        uow.orders.add(order)

    try:
        async with uows() as uow:
            stored = await uow.orders.get_by_id(order.id)
            assert stored is not None
            stored.place()
            raise RuntimeError("something went wrong")
    except RuntimeError:
        pass

    async with uows() as uow:
        stored = await uow.orders.get_by_id(order.id)
        assert stored is not None
        assert stored.status is OrderStatus.DRAFT  # the change was rolled back
```

Run `pytest`. Each contract test appears twice in the report, once per
implementation. If you ever add a behaviour to one repository and forget the other,
a contract test fails and tells you.

!!! tip "Use the production database where it matters"
    SQLite is a good default for integration tests, but it cannot check what is
    specific to your production database: row locks, error codes, JSON columns. If
    you rely on those, run the integration tests against the same kind of database
    in your CI.

## Recap

- Test the **domain** and the **mappers** with no database at all.
- Test **use cases** with `InMemoryRepository` and a small fake unit of work, so
  they run in milliseconds.
- Keep the fake honest with **contract tests** that run against both
  implementations.
- Keep a **few** integration tests for what only the database can tell you.

That completes the tutorial. You have an aggregate with rules and events, stored
and loaded through a repository, used by a transactional use case, and tested at
every level.

Where to go next:

- Do something specific: the [how-to guides](../how-to/use-with-sqlalchemy.md).
- Understand why it works this way:
  [Persistence](../concepts/persistence.md) and
  [Transactions and consistency](../concepts/transactions-and-consistency.md).
- Look something up: the [API reference](../../reference/API%20reference/application.md).
