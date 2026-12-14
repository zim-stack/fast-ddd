<!-- docs-test: uses tutorial -->
# React to domain events

An aggregate records what happened (`OrderPlaced`); other parts of your application
should react (send a confirmation, update a projection). This guide shows how to
hand committed events to handlers inside the same process.

If the reaction must survive a crash, or happens in **another service**, use the
[transactional outbox](use-the-outbox.md) instead. In-process events are announced
*after* the commit and are lost if the process dies at that moment.

The examples build on the project from the [tutorial](../tutorial/index.md).

## How events reach your code

The unit of work hands the committed events to an **event publisher**: any object
with an `async publish_all(events)` method. You give it to the factory:

<!-- docs-test: skip -->
```python
uows = AlchemyUowFactory(AlchemyShopUow, session_factory, event_publisher=bus)
```

The library does not ship an event bus, because what you need (a queue, retries, a
framework's own bus) differs per application. If you already have one with
`publish_all`, pass it as it is. Otherwise a small bus is easy to write, and the one
below is a good starting point.

## Write a bus

The most important property of a publisher: **return quickly**. The use case that
produced the events is waiting for `publish_all`, so the publisher should enqueue
the events and let a worker run the handlers:

```python title="shop/application/bus.py"
import asyncio
import logging
from collections import defaultdict
from collections.abc import Awaitable, Callable, Sequence

from {{ import_name }}.domain.events import DomainEvent

logger = logging.getLogger(__name__)

type Handler = Callable[[DomainEvent], Awaitable[None]]


class InProcessBus:
    def __init__(self) -> None:
        self._handlers: dict[type[DomainEvent], list[Handler]] = defaultdict(list)
        self._queue: asyncio.Queue[DomainEvent] = asyncio.Queue()
        self._worker: asyncio.Task[None] | None = None

    def subscribe(self, event_type: type[DomainEvent], handler: Handler) -> None:
        self._handlers[event_type].append(handler)

    async def publish_all(self, events: Sequence[DomainEvent]) -> None:
        for event in events:
            self._queue.put_nowait(event)  # returns at once; the worker does the rest

    async def start(self) -> None:
        self._worker = asyncio.create_task(self._run())

    async def stop(self) -> None:
        await self._queue.join()  # let the handlers finish what was published
        if self._worker is not None:
            self._worker.cancel()

    async def _run(self) -> None:
        while True:
            event = await self._queue.get()
            try:
                for handler in self._handlers.get(type(event), []):
                    await handler(event)
            except Exception:
                logger.exception("A handler for %s failed", type(event).__name__)
            finally:
                self._queue.task_done()
```

This bus is deliberately small. It has an unbounded queue (a real one should decide
what to do when the queue is full: block, time out, or reject), it runs handlers one
at a time, and it does not retry. Those are the choices that belong to **your** bus.

## Write a handler that does its own transaction

A handler runs **after** the original transaction committed, so it is not part of it.
When it needs to change something, it opens a **new** unit of work with the factory,
which also means its own events are published in turn:

```python title="tests/test_handlers.py"
from uuid import uuid4

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from {{ import_name }}.domain.events import DomainEvent
from {{ import_name }}.infrastructure.persistence.sqlalchemy.alchemy_uow import AlchemyUowFactory

from shop.application.bus import InProcessBus
from shop.application.place_order import PlaceOrder, PlaceOrderHandler
from shop.domain.order import Money, Order, OrderPlaced
from shop.infrastructure.uow import AlchemyShopUow


async def test_a_handler_reacts_to_a_committed_event(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    reader = AlchemyUowFactory(AlchemyShopUow, session_factory)  # no bus: just reads
    confirmations: list[str] = []

    async def send_confirmation(event: DomainEvent) -> None:
        assert isinstance(event, OrderPlaced)
        async with reader() as uow:  # a NEW transaction, after the commit
            order = await uow.orders.get_by_id(event.order_id)
            assert order is not None
            confirmations.append(f"order {order.id} is {order.status}")

    bus = InProcessBus()
    bus.subscribe(OrderPlaced, send_confirmation)
    await bus.start()
    uows = AlchemyUowFactory(AlchemyShopUow, session_factory, event_publisher=bus)
    order = Order.create(customer_id=uuid4())
    order.add_line("book", 1, Money(1500, "EUR"))
    async with uows() as uow:
        uow.orders.add(order)

    await PlaceOrderHandler(uows)(PlaceOrder(order.id))
    await bus.stop()

    assert confirmations == [f"order {order.id} is placed"]


async def test_a_failing_handler_does_not_affect_the_use_case(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async def always_fails(event: DomainEvent) -> None:
        raise RuntimeError("the mail server is down")

    bus = InProcessBus()
    bus.subscribe(OrderPlaced, always_fails)
    await bus.start()
    uows = AlchemyUowFactory(AlchemyShopUow, session_factory, event_publisher=bus)
    order = Order.create(customer_id=uuid4())
    order.add_line("book", 1, Money(1500, "EUR"))
    async with uows() as uow:
        uow.orders.add(order)

    await PlaceOrderHandler(uows)(PlaceOrder(order.id))  # no exception
    await bus.stop()

    async with uows() as uow:
        stored = await uow.orders.get_by_id(order.id)
        assert stored is not None and stored.status == "placed"
```

## What to expect

- **Handlers see committed data.** The events are published only after a successful
  commit, and nothing is published for a rolled-back transaction.
- **Order of events.** Each aggregate's events keep the order they were recorded
  in. Events of different aggregates in one transaction are merged by their
  `occurred_at` time.
- **A failing publisher cannot undo the use case.** If `publish_all` raises, the error
  is logged, passed to the optional `on_dispatch_error` callback, and **not**
  propagated: the data is committed. Use the callback to alert:

  <!-- docs-test: skip -->
  ```python
  AlchemyUowFactory(
      AlchemyShopUow,
      session_factory,
      event_publisher=bus,
      on_dispatch_error=lambda error, events: logger.error("lost %d events", len(events)),
  )
  ```

- **Cancellation still propagates.** The unit of work isolates `Exception`, not task
  cancellation.
- **No guarantee across a crash.** If the process dies between the commit and the
  publish, the in-process events are gone. That is the reason the outbox exists.

## See also

- [Use the transactional outbox](use-the-outbox.md) for events that must not be lost.
- [Events and the outbox](../concepts/events-and-the-outbox.md) for the guarantees of
  each approach.
