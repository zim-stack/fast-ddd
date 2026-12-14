---
hide:
  - navigation
---

# Fast DDD

**Domain-Driven Design for FastAPI services.**

{{ project_name }} gives you `Aggregate` and `Entity` building blocks, wired together
with `Repository` and `UnitOfWork` abstractions and a SQLAlchemy persistence layer,
so you can start from a tested structure instead of assembling one from scratch.

Your domain model stays independent of the database: business rules live in
plain Python objects and can be tested without a database.

## Key features

- **Domain building blocks**: `Aggregate`, `Entity`, `ValueObject`.
- **Private state, frozen snapshots**: aggregates keep their data private and
  hand out immutable snapshots, declared with dataclasses or attrs.
- **Persistence-ignorant domain**: the domain model knows nothing about tables or sessions.
- **Repository and Unit of Work**: load aggregates, change them, and commit once. A
  clean exit commits, an exception rolls back, and changes are detected for you.
- **Safe concurrent updates**: optimistic locking that covers the whole aggregate, with
  retryable errors, and row locks where the database has them.
- **Domain events and a transactional outbox**: events are published after the commit,
  and can be written atomically with the change for reliable delivery.
- **Testable by design**: an in-memory repository and a mapper round-trip check, so you
  can test without a database.
- **FastAPI friendly**: one unit of work per request through dependency injection, and
  errors that carry their own HTTP status.

## Installation

Supports python version 3.13 and later.

```shell
pip install {{ project_name }}
```

### Optional extras:
- attrs flavor data-transfer objects: `pip install "fast-ddd[attrs]"`.
- SQLAlchemy persistence `pip install "fast-ddd[sqlalchemy]"`.
- attrs and SQLAlchemy `pip install "fast-ddd[attrs,sqlalchemy]"`

## A minimal example

<!-- Teaser: “this is what the code looks like”, incomplete -->

The domain: an aggregate with private state, a frozen snapshot, and a business rule.

```python
from dataclasses import dataclass

from {{ import_name }}.domain.aggregate import Aggregate
from {{ import_name }}.domain.flavors.dataclass_models import (
    DataclassSnapshot,
    DataclassState,
)


# class Money(ValueObject):
#     amount: int
#     currency: str
    

@dataclass(kw_only=True)
class OrderState(DataclassState[int]):  # mutable, private to the aggregate
    paid: bool = False


@dataclass(frozen=True, kw_only=True)
class OrderSnapshot(DataclassSnapshot[int]):  # frozen: what gets persisted
    paid: bool = False


class Order(Aggregate[int, OrderSnapshot, OrderState]):
    def pay(self) -> None:
        # business rules and invariants live here, not in the API layer
        if self._state.paid:
            raise ValueError("the order is already paid")
        self._state.paid = True
```

The use case: an application service that depends on a unit of work and nothing
else. (`OrderUow` is the unit of work that provides an `orders` repository; the
[tutorial](learn/tutorial/unit-of-work.md) builds one.)

<!-- docs-test: skip -->
```python
@dataclass(frozen=True)
class PayOrder:
    order_id: int
    

class PayOrderHandler:
    """Application service"""
    
    def __init__(self, uow: OrderUow) -> None:
        self._uow = uow
    
    async def __call__(self, command: PayOrder) -> None:
        async with self._uow:
            order = await self._uow.orders.get_by_id(command.order_id)
            if order is None:
                raise OrderNotFound(command.order_id)
            order.pay()
        # leaving the block commits; if anything raised, it rolled back
```

The application service loads an aggregate through a repository, calls domain behavior on it,
and the unit of work commits when the block ends. It never touches the database directly,
and it never calls `save()`: the changed aggregate is detected and written for you.


## Is this for you?

{{ project_name }} targets services, including small microservices, whose business
logic is complex enough that the domain model should not be tied to the database schema.

If your service is mostly CRUD, an Active Record framework such as Django
(with its admin) is probably the better choice. See [Motivation](about/motivation.md)
for the full reasoning and the [trade-offs](learn/concepts/when-not-to-use-this.md).


## Where to go next

The documentation follows four kinds of need: learning, doing, understanding and
looking up.

| I want to...                         | Go to                                         |
| ------------------------------------ | --------------------------------------------- |
| Understand why this exists           | [Motivation](about/motivation.md)                   |
| Get something running in 5 minutes   | [Quickstart](learn/getting-started.md)   |
| Learn step by step                   | [Tutorial](learn/tutorial/index.md)                 |
| Understand the concepts              | [Concepts](learn/concepts/ddd-primer.md)            |
| Model entities and aggregates        | [Entities and aggregates](learn/concepts/entities-and-aggregates.md) |
| Understand how storing works         | [Persistence](learn/concepts/persistence.md) and [Transactions and consistency](learn/concepts/transactions-and-consistency.md) |
| Solve a specific problem             | [How-to guides](learn/how-to/add-a-field.md)        |
| Look up an error                     | [Errors](reference/errors.md)                       |
| Look up the API                      | [API reference](reference/API%20reference/application.md) |
