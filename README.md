<!-- --8<-- [start:heading] -->

<!-- TODO replace h1 with a logo when ready -->
<h1 align="center">Fast DDD</h1>

<!-- for example:
<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/vllm-project/vllm/main/docs/assets/logos/vllm-logo-text-dark.png">
    <img alt="vLLM" src="https://raw.githubusercontent.com/vllm-project/vllm/main/docs/assets/logos/vllm-logo-text-light.png" width=55%>
  </picture>
</p>
-->

<h3 align="center">
    Domain-Driven Design for FastAPI services
</h3>

<!-- TODO update status -->

> **Status: Work in progress.** This project has no releases yet. 
> APIs and project structure may change before `0.1.0`.

<!-- --8<-- [end:heading] -->

<!-- TODO add links: 
  Test, Coverage, Package Version, Supported Python versions 
  see examples at https://raw.githubusercontent.com/fastapi/fastapi/refs/heads/master/README.md
-->

---

**Documentation**: [https://zim-stack.github.io/fast-ddd](https://zim-stack.github.io/fast-ddd)

**Source code**: [https://github.com/zim-stack/fast-ddd](https://github.com/zim-stack/fast-ddd)

---

<!-- --8<-- [start:overview] -->

fast-ddd library gives you `Aggregate` and `Entity` building blocks, wired together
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

<!-- --8<-- [end:overview] -->

<!-- TODO add ## Sponsors -->

<!-- --8<-- [start:installation] -->

## Installation

Supports python version 3.13 and later.

```shell
pip install fast-ddd
```

### Optional extras:
- attrs flavor data-transfer objects: `pip install "fast-ddd[attrs]"`.
- SQLAlchemy persistence `pip install "fast-ddd[sqlalchemy]"`.
- attrs and SQLAlchemy `pip install "fast-ddd[attrs,sqlalchemy]"`

<!-- --8<-- [end:installation] -->

<!-- --8<-- [start:minimal-example] -->

## A minimal example

<!-- Teaser: “this is what the code looks like”, incomplete -->

The domain: an aggregate with private state, a frozen snapshot, and a business rule.

```python
from dataclasses import dataclass

from fast_ddd.domain.aggregate import Aggregate
from fast_ddd.domain.flavors.dataclass_models import (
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
else. (`OrderUow` is the unit of work that provides an `orders` repository.)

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

<!-- --8<-- [end:minimal-example] -->

## Where to go next
Check documentation [getting started](docs/learn/getting-started.md) guide for a complete example.


## Contact
- For technical questions and feature requests, please use GitHub [Issues](https://github.com/zim-stack/fast-ddd/issues)

## License
This project is licensed under the terms of the [MIT license](docs/about/license.md).
