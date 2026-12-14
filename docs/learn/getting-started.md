## Requirements
fast-ddd requires Python 3.13 or newer

## Installation

```shell
pip install {{ project_name }}
```

The core, which is everything in the domain layer, works with the standard library
only. Two optional extras add what you may need around it:

```shell
pip install "fast-ddd[attrs]"       # declare states and snapshots with attrs
pip install "fast-ddd[sqlalchemy]"  # store aggregates with SQLAlchemy (async)
```

[Why attrs?](faq/why-attrs.md) explains when attrs is worth adding. The SQLAlchemy
extra is first used in [chapter 4 of the tutorial](tutorial/persistence-mapping.md).

## Quick Start
<!--
Hands-on smallest working example: “make it run on your machine” 
A complete file you can copy, plus run command
-->

Save this as `quickstart.py`. It models a tiny `Order` aggregate, changes it
through a command, and then rebuilds it from a snapshot, which is exactly what a
repository does when it loads an aggregate from storage.

```python
from dataclasses import dataclass
from uuid import UUID, uuid4

from {{ import_name }}.domain.aggregate import Aggregate
from {{ import_name }}.domain.events import DomainEvent
from {{ import_name }}.domain.flavors.dataclass_models import (
    DataclassSnapshot,
    DataclassState,
)


@dataclass(frozen=True, kw_only=True)
class OrderPlaced(DomainEvent):  # an immutable fact, with an id and a timestamp
    order_id: UUID


@dataclass(kw_only=True)
class OrderState(DataclassState[UUID]):  # mutable, private to the aggregate
    customer_id: UUID
    placed: bool = False


@dataclass(frozen=True, kw_only=True)
class OrderSnapshot(DataclassSnapshot[UUID]):  # frozen: what you store or publish
    customer_id: UUID
    placed: bool = False


class Order(Aggregate[UUID, OrderSnapshot, OrderState]):
    @classmethod
    def create(cls, customer_id: UUID) -> "Order":
        return cls(OrderSnapshot(id=uuid4(), customer_id=customer_id))

    def place(self) -> None:
        if self._state.placed:
            raise ValueError("order is already placed")
        self._state.placed = True
        self.record_event(OrderPlaced(order_id=self.id))


order = Order.create(customer_id=uuid4())
order.place()

snapshot = order.to_snapshot()  # a frozen copy of the state
print(snapshot)

restored = Order(snapshot)  # what a repository does when it loads an order
assert restored == order  # aggregates are equal when their ids are equal
print(order.pull_domain_events())
```

Run it:

```shell
python quickstart.py
```

You should see the snapshot, then the recorded event, similar to:

```text
OrderSnapshot(id=UUID('...'), customer_id=UUID('...'), placed=True)
[OrderPlaced(event_id=UUID('...'), occurred_at=datetime.datetime(...), order_id=UUID('...'))]
```

What just happened:

- `OrderState` holds the working data and stays private inside the aggregate.
- `OrderSnapshot` is a frozen copy. It is what you hand to storage or to other
  layers, and it is what an aggregate is rebuilt from.
- `place()` is a **command**: it checks a rule, changes the state and records a
  **domain event**. Every `DomainEvent` gets a unique `event_id` and an
  `occurred_at` timestamp for free.
- No database was involved. The domain model is plain Python.

### Recommended Project Layout

Keep the domain in its own package and let every other layer depend on it, never
the other way round. The domain imports nothing from FastAPI, SQLAlchemy or any
other infrastructure:

```text
src/shop/
├── domain/
│   └── orders/
│       ├── __init__.py
│       ├── order.py          # the Order aggregate, its state and snapshot
│       ├── order_line.py     # inner entities and value objects
│       ├── events.py         # domain events
│       └── errors.py         # domain errors
├── application/
│   ├── ports.py              # what the application needs: repositories, unit of work
│   └── place_order.py        # use cases, one per command
└── infrastructure/
    ├── orm.py                # the tables
    ├── mappers.py            # aggregate <-> rows
    ├── repositories.py       # repository adapters
    └── uow.py                # the unit of work
```

Group the domain by aggregate (`orders/`, `customers/`, ...) rather than by technical
role (`entities/`, `events/`, ...). Everything that must change together then lives
together, and each aggregate stays easy to find and to move. The arrows only point
inwards: `infrastructure` and `application` import `domain`, and `domain` imports
neither.

It works, now go to the [tutorial](tutorial/index.md).
