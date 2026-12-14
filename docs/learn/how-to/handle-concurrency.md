<!-- docs-test: uses tutorial -->
# Handle concurrent updates

Two requests load the same aggregate and both change it. This guide shows how to
detect that, retry a use case when it loses the race, and lock a row when waiting
is better than retrying.

The examples use the `Order` and the unit of work from the
[tutorial](../tutorial/index.md).

## Detect a conflict (the default)

You do not have to switch anything on. Every aggregate that is stored through a
repository has a `version`, and the unit of work checks it when it writes. A
use case that loaded an aggregate, and then finds that someone else changed it
before this transaction committed, fails with `ConcurrencyError`:

```python title="tests/test_conflict.py"
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from {{ import_name }}.application.ports.exceptions import ConcurrencyError
from {{ import_name }}.infrastructure.persistence.sqlalchemy.alchemy_uow import AlchemyUowFactory

from shop.domain.order import Money, Order
from shop.infrastructure.uow import AlchemyShopUow


async def test_the_slower_writer_gets_a_concurrency_error(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    uows = AlchemyUowFactory(AlchemyShopUow, session_factory)
    order = Order.create(customer_id=uuid4())
    async with uows() as uow:
        uow.orders.add(order)

    with pytest.raises(ConcurrencyError):
        async with uows() as slow:
            mine = await slow.orders.get_by_id(order.id)
            assert mine is not None
            async with uows() as fast:  # loads the same version, finishes first
                theirs = await fast.orders.get_by_id(order.id)
                assert theirs is not None
                theirs.add_line("pen", 1, Money(250, "EUR"))
            mine.add_line("mug", 1, Money(900, "EUR"))
```

Three facts about the check:

- **It covers the whole aggregate.** Changing only an order line still bumps the
  order's version, so two requests that edit different lines of one order
  conflict. That is intended: an aggregate is one consistency boundary.
- **Nothing is written by the loser.** The transaction rolls back, and the winner's
  change stands.
- **Reading never conflicts.** An aggregate that was loaded but not changed is not
  written and keeps its version.

## Retry the use case

`ConcurrencyError` is a `TransientError`: running the use case again, which loads
fresh data, can succeed. The library never retries for you, because only you know
whether a use case is safe to repeat. A small helper does it:

```python title="shop/application/retry.py"
import asyncio
from collections.abc import Awaitable, Callable

from {{ import_name }}.application.ports.exceptions import TransientError


async def retry_on_conflict[T](
    use_case: Callable[[], Awaitable[T]], *, attempts: int = 3, delay: float = 0.05
) -> T:
    """Run `use_case`, again if it fails with a retryable error."""
    for attempt in range(1, attempts + 1):
        try:
            return await use_case()
        except TransientError:
            if attempt == attempts:
                raise
            await asyncio.sleep(delay * attempt)  # back off a little more each time
    raise AssertionError("unreachable")
```

Pass a function that runs the **whole** use case, including opening the unit of
work. A unit of work is single-use, so every attempt needs a new one:

```python title="tests/test_retry.py"
from uuid import uuid4

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from {{ import_name }}.infrastructure.persistence.sqlalchemy.alchemy_uow import AlchemyUowFactory

from shop.application.retry import retry_on_conflict
from shop.domain.order import Money, Order
from shop.infrastructure.uow import AlchemyShopUow


async def test_a_conflicting_use_case_succeeds_on_the_second_attempt(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    uows = AlchemyUowFactory(AlchemyShopUow, session_factory)
    order = Order.create(customer_id=uuid4())
    async with uows() as uow:
        uow.orders.add(order)
    attempts: list[int] = []

    async def add_mug() -> None:
        attempts.append(1)
        async with uows() as uow:
            stored = await uow.orders.get_by_id(order.id)
            assert stored is not None
            if len(attempts) == 1:  # somebody else gets in first, once
                async with uows() as other:
                    theirs = await other.orders.get_by_id(order.id)
                    assert theirs is not None
                    theirs.add_line("pen", 1, Money(250, "EUR"))
            stored.add_line("mug", 1, Money(900, "EUR"))

    await retry_on_conflict(add_mug)

    assert len(attempts) == 2
    async with uows() as uow:
        final = await uow.orders.get_by_id(order.id)
        assert final is not None
        assert [line.sku for line in final.lines] == ["pen", "mug"]
```

!!! warning "Only retry what is safe to repeat"
    A retry runs the use case again from the start, including anything it does
    *outside* the database (sending an email, charging a card). Retry use cases
    whose only effect is the transaction, or make the other effects idempotent.

## Lock the row instead of retrying

When conflicts are frequent, or the use case is expensive to repeat, you can make
the second writer **wait** instead of fail. `get_by_id_for_update` loads the
aggregate and locks its row until the transaction ends:

<!-- docs-test: skip -->
```python
async with uows() as uow:
    order = await uow.orders.get_by_id_for_update(order_id)
    # Any other transaction that asks for this order's lock now waits here.
    order.place()
```

- It takes a database row lock (`SELECT ... FOR UPDATE`) on the **root row** of the
  aggregate, which is enough to serialise writers of that aggregate.
- With `nowait=True` it fails at once instead of waiting, with
  `LockNotAvailableError`:

  <!-- docs-test: skip -->
  ```python
  order = await uow.orders.get_by_id_for_update(order_id, nowait=True)
  ```

- If the aggregate was **already loaded** in this transaction, it is re-read in
  place, so you always work with the data as it is under the lock. If that
  aggregate has unsaved changes, `StaleAggregateError` is raised instead of
  discarding them: take the lock first, then change the aggregate.
- Databases without row locks (SQLite) raise `UnsupportedCapabilityError`:

```python title="tests/test_locking.py"
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from {{ import_name }}.application.ports.repository import UnsupportedCapabilityError
from {{ import_name }}.infrastructure.persistence.sqlalchemy.alchemy_uow import AlchemyUowFactory

from shop.infrastructure.uow import AlchemyShopUow


async def test_sqlite_has_no_row_locks(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    uows = AlchemyUowFactory(AlchemyShopUow, session_factory)

    with pytest.raises(UnsupportedCapabilityError):
        async with uows() as uow:
            await uow.orders.get_by_id_for_update(uuid4())
```

Locking is also optimistic's partner, not its replacement: the version check keeps
working underneath, so a bug that forgets to lock still cannot overwrite a change
silently.

## Which one should I use?

| | Retry (optimistic) | Lock (pessimistic) |
|---|---|---|
| Works on every database | Yes | Only where the database has row locks |
| Cost when there is no conflict | None | A lock on every read |
| Cost when there is a conflict | The use case runs again | The second writer waits |
| Best when | Conflicts are rare | Conflicts are frequent, or repeating is costly |

Start with the default and a retry. Add locking only where you can show that
conflicts are frequent.

## See also

- [Transactions and consistency](../concepts/transactions-and-consistency.md) for why
  the version covers the whole aggregate.
- [Errors](../../reference/errors.md) for every error the unit of work raises.
