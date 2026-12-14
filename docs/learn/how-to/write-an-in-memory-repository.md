<!-- docs-test: uses tutorial -->
# Write an in-memory repository

You want to test a use case without a database. The library ships
`InMemoryRepository`, a repository that keeps snapshots in a dictionary and behaves
like a database-backed one **inside one unit of work**. This guide shows how to add
your own queries to it and how to wrap it in a fake unit of work.

The [tutorial's testing chapter](../tutorial/testing.md) uses the result in a full
example; this guide is the reference for the details.

## Bind it to your aggregate

Subclass `InMemoryRepository` and name the aggregate, the same way you do for a real
repository. The id type defaults to `UUID`:

```python title="tests/inmem.py"
from uuid import UUID

from {{ import_name }}.infrastructure.persistence.testing import InMemoryRepository

from shop.application.ports import OrderRepository
from shop.domain.order import Order


class InMemoryOrders(InMemoryRepository[Order], OrderRepository):
    async def get_by_customer(self, customer_id: UUID) -> list[Order]:
        return [
            self._load(snapshot)
            for snapshot in self._stored_snapshots()
            if snapshot.customer_id == customer_id
        ]
```

Custom lookups are built from two helpers meant for subclasses:

- `_stored_snapshots()` returns the **committed** snapshots, without anything removed
  in this session. Filter them with plain Python.
- `_load(snapshot)` turns a snapshot into the tracked aggregate. Always go through it:
  it returns the same object for the same id and remembers it for change detection.

## Put data in, and look at what was stored

```python title="tests/test_in_memory.py"
from uuid import uuid4

import pytest

from shop.domain.order import Money, Order, OrderError, OrderStatus

from tests.inmem import InMemoryOrders


def order_with_a_line() -> Order:
    order = Order.create(customer_id=uuid4())
    order.add_line("book", 1, Money(1500, "EUR"))
    return order


async def test_seed_puts_data_straight_into_the_committed_store() -> None:
    orders = InMemoryOrders()
    order = order_with_a_line()

    orders.seed(order)  # as if it had been saved in an earlier transaction

    assert (await orders.get_by_id(order.id)) is not None
    assert orders.snapshots[order.id].status is OrderStatus.DRAFT  # a copy of what is stored
```

`seed()` is for the **arrange** step of a test. `snapshots` is a copy of the committed
data by id, for the **assert** step.

## Commit and roll back

The repository has no unit of work behind it, so you end the "transaction" yourself.
Nothing is stored until `commit()`:

```python title="tests/test_in_memory.py"
async def test_nothing_is_stored_until_commit() -> None:
    orders = InMemoryOrders()
    order = order_with_a_line()

    orders.add(order)
    assert orders.snapshots == {}  # added, not committed

    orders.commit()
    assert order.id in orders.snapshots


async def test_rollback_discards_everything() -> None:
    orders = InMemoryOrders()
    order = order_with_a_line()
    orders.seed(order)

    loaded = await orders.get_by_id(order.id)
    assert loaded is not None
    loaded.place()
    orders.rollback()

    assert orders.snapshots[order.id].status is OrderStatus.DRAFT


async def test_only_changed_aggregates_are_written_and_invariants_are_checked() -> None:
    orders = InMemoryOrders()
    order = order_with_a_line()
    orders.seed(order)
    loaded = await orders.get_by_id(order.id)
    assert loaded is not None

    loaded._state.lines.append(loaded._state.lines[0])  # a bug: the same line twice

    with pytest.raises(OrderError, match="at most one line per product"):
        orders.commit()  # writing uses to_snapshot(), so invariants are checked
    assert len(orders.snapshots[order.id].lines) == 1  # and nothing was written
```

A **fake unit of work** simply calls `commit()` when its block ends normally and
`rollback()` when it raises. The
[tutorial](../tutorial/testing.md#a-fake-repository-and-a-fake-unit-of-work) shows one.

## What it does and does not do

It behaves like the real repository in these ways:

- `get_by_id` returns a **new aggregate built from the stored snapshot**, and the
  **same object** again until the session ends.
- `add`, `remove` and changes to loaded aggregates are written by `commit()` and
  discarded by `rollback()`.
- Writing uses `to_snapshot()`, so **invariants are validated** like in production,
  and only aggregates that actually changed are written.

It is a simplification in these ways:

- `get_by_id_for_update` is the same as `get_by_id`: with no concurrency there is
  nothing to lock.
- There is no version check, so it cannot reproduce a `ConcurrencyError`. Test
  conflicts against the real database.
- It is not a unit of work: nothing publishes events and nothing is written to an
  outbox.

Keep it honest with a **contract test** that runs the same assertions against the
fake and the real repository, as the tutorial shows.

## Ids that are not UUIDs

`next_id()` generates a `uuid4` for `UUID` ids and the next integer for `int` ids
(one more than the highest known). For any other id type it raises
`UnsupportedCapabilityError`; override `next_id()` in your subclass:

```python title="tests/test_in_memory_ids.py"
from dataclasses import dataclass

from {{ import_name }}.domain.aggregate import Aggregate
from {{ import_name }}.domain.flavors.dataclass_models import (
    DataclassSnapshot,
    DataclassState,
)
from {{ import_name }}.infrastructure.persistence.testing import InMemoryRepository


@dataclass(kw_only=True)
class TicketState(DataclassState[int]):
    title: str


@dataclass(frozen=True, kw_only=True)
class TicketSnapshot(DataclassSnapshot[int]):
    title: str


class Ticket(Aggregate[int, TicketSnapshot, TicketState]):
    pass


class InMemoryTickets(InMemoryRepository[Ticket, int]):
    pass


async def test_integer_ids_count_up() -> None:
    tickets = InMemoryTickets()
    assert await tickets.next_id() == 1

    tickets.seed(Ticket(TicketSnapshot(id=7, title="old")))

    assert await tickets.next_id() == 8
```

If the aggregate class cannot be read from the type arguments (for example in a
generic helper), pass it to the constructor: `InMemoryTickets(aggregate_cls=Ticket)`.
