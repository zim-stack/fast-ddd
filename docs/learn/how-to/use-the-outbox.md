<!-- docs-test: uses tutorial -->
# Use the transactional outbox

You want other systems to hear about what happened, **reliably**: if an order is
placed, the announcement must go out, and if the transaction rolls back, it must
not. The transactional outbox does that by writing the announcement to a table in
the **same transaction** as the change, and publishing it from there afterwards.

[Events and the outbox](../concepts/events-and-the-outbox.md) explains the pattern
and its guarantees. This guide switches it on. The examples build on the project
from the [tutorial](../tutorial/index.md).

## 1. Add the outbox table

Add `OutboxMixin` to a model of your own:

```python title="shop/infrastructure/outbox.py"
from {{ import_name }}.infrastructure.persistence.sqlalchemy.outbox import OutboxMixin

from shop.infrastructure.orm import Base
from shop.infrastructure.uow import AlchemyShopUow


class OutboxORM(OutboxMixin, Base):
    __tablename__ = "outbox_records"


class OutboxShopUow(AlchemyShopUow):
    outbox_orm_cls = OutboxORM  # tells the unit of work which table to use
```

The mixin gives the table an id, the event type, a JSON payload (`JSONB` on
PostgreSQL), the aggregate type and id that recorded the event, and the
`created_at` and `dispatched_at` timestamps.

!!! tip "Add an index"
    The relay looks for rows that have no `dispatched_at`, oldest first. Add an index
    that suits your database, typically on `(dispatched_at, created_at)`. The mixin
    does not pick one for you because the best index differs per database.

## 2. Decide which events leave the service

Domain events are internal and may change freely. What other systems receive is a
**contract**, so you define separate *integration events* and say which domain events
produce one. Events the mapper maps to `None` stay inside the service:

```python title="shop/application/integration.py"
from dataclasses import dataclass

from {{ import_name }}.application.ports.outbox import IntegrationEvent, IntegrationEventMapper
from {{ import_name }}.domain.events import DomainEvent

from shop.domain.order import OrderPlaced


@dataclass(frozen=True, kw_only=True)
class OrderPlacedV1:
    order_id: str
    amount: int
    currency: str
    event_type: str = "order.placed.v1"


class ShopEventMapper(IntegrationEventMapper):
    def to_integration_event(self, event: DomainEvent) -> IntegrationEvent | None:
        if isinstance(event, OrderPlaced):
            return OrderPlacedV1(
                order_id=str(event.order_id),
                amount=event.total.amount,
                currency=event.total.currency,
            )
        return None  # every other domain event stays internal
```

An integration event is any object with an `event_type`. The default serializer turns
dataclasses and attrs classes into JSON-compatible dictionaries (UUIDs, datetimes,
enums and decimals become strings or values). To use another library such as
pydantic or adaptix, pass your own serializer: anything with a
`dump(event) -> dict` method.

## 3. Switch it on

Give the factory an `OutboxWriter`:

```python title="tests/test_outbox.py"
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from {{ import_name }}.application.ports.outbox import OutboxRecord
from {{ import_name }}.infrastructure.persistence.outbox import OutboxWriter
from {{ import_name }}.infrastructure.persistence.outbox_relay import relay_once
from {{ import_name }}.infrastructure.persistence.sqlalchemy.alchemy_uow import AlchemyUowFactory

from shop.application.integration import ShopEventMapper
from shop.application.place_order import PlaceOrder, PlaceOrderHandler
from shop.domain.order import Money, Order
from shop.infrastructure.outbox import OutboxORM, OutboxShopUow


class CollectingPublisher:
    def __init__(self) -> None:
        self.records: list[OutboxRecord] = []

    async def publish(self, record: OutboxRecord) -> None:
        self.records.append(record)


async def test_the_event_is_stored_with_the_change_and_then_relayed(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    uows = AlchemyUowFactory(
        OutboxShopUow, session_factory, outbox_writer=OutboxWriter(ShopEventMapper())
    )
    order = Order.create(customer_id=uuid4())
    order.add_line("book", 1, Money(1500, "EUR"))
    async with uows() as uow:
        uow.orders.add(order)

    await PlaceOrderHandler(uows)(PlaceOrder(order.id))

    async with session_factory() as session:  # what is in the database now?
        rows = (await session.execute(select(OutboxORM))).scalars().all()
    assert [row.event_type for row in rows] == ["order.placed.v1"]
    assert rows[0].payload["amount"] == 1500
    assert (rows[0].aggregate_type, rows[0].aggregate_id) == ("Order", str(order.id))
    assert rows[0].dispatched_at is None  # waiting for the relay

    publisher = CollectingPublisher()
    assert await relay_once(uows, publisher, batch_size=10) == 1
    assert await relay_once(uows, publisher, batch_size=10) == 0  # nothing left
    assert [r.event_type for r in publisher.records] == ["order.placed.v1"]
```

The record was written in the same transaction as the placed order. If the
transaction had rolled back, so would the record; if the process had crashed right
after the commit, the record would still be there, waiting.

## 4. Publish from the outbox

A **relay** reads undispatched records and sends them to your broker. The library
provides one batch, `relay_once`; running it is a deployment concern.

Implement `OutboxPublisher`, a single `publish(record)` method that raises if the
record could not be delivered:

<!-- docs-test: skip -->
```python
class BrokerPublisher:
    async def publish(self, record: OutboxRecord) -> None:
        await broker.send(
            topic=record.event_type,
            key=record.aggregate_id,   # per-aggregate ordering on the consumer side
            message_id=str(record.id), # consumers deduplicate on this
            body=record.payload,
        )
```

Then run batches in a loop from a worker process of your own:

<!-- docs-test: skip -->
```python
async def run_relay(uows, publisher, *, interval: float = 1.0) -> None:
    while True:
        published = await relay_once(uows, publisher, batch_size=100)
        if published == 0:
            await asyncio.sleep(interval)  # drained: wait before polling again
```

How `relay_once` behaves, so you can reason about it:

- It runs in **one transaction**: it fetches a batch (locked, where the database
  supports it), publishes each record, then marks them dispatched.
- If any `publish` raises, **nothing is marked** and the whole batch is retried.
- That makes delivery **at-least-once**: a crash between publishing and the commit
  publishes the batch again. **Consumers must tolerate duplicates**, for example by
  remembering the record `id`.
- On PostgreSQL the fetch uses `FOR UPDATE SKIP LOCKED`, so several relays can run in
  parallel and never take the same record. SQLite serialises writers, so one relay
  is safe there. Databases with neither are refused with
  `UnsupportedCapabilityError` instead of risking duplicates.
- The transaction stays open while publishing, so keep `batch_size` modest.

## Know the limits

- **Order.** Records are published oldest first by `created_at`, and records written
  together keep their order. But `created_at` is not commit order across
  transactions, so do not rely on a global order. If a consumer needs events of one
  aggregate in order, partition by `aggregate_id`.
- **Housekeeping.** Dispatched rows stay until you delete them. Delete or archive
  them on a schedule.
- **Monitoring.** The number and age of undispatched rows tells you whether the relay
  keeps up.
