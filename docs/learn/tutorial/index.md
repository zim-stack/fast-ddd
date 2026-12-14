<!-- 
One running example (e.g. orders or bookings) that grows each chapter. 
Every chapter should end in runnable, tested code.
-->

# Tutorial

In this tutorial you build a small **ordering** service, one chapter at a time:
first its domain model, then the code that stores it, and finally the use cases
and tests around it. Each chapter adds a few concepts to the same running example
and ends with code you can run and tests that pass.

## What we build

A customer creates an order, adds lines to it (a product, a quantity and a unit
price), then either places or cancels it. The business rules we model along the
way:

- an order belongs to one customer and has a currency;
- lines can only be added or removed while the order is a draft;
- a line has a positive quantity, and an order has at most one line per product;
- an order can only be placed when it has at least one line;
- placing or cancelling an order is announced with a domain event.

By the end you have an `Order` aggregate with inner entities, value objects,
invariants and domain events, **stored in a database**, used by a transactional
use case, and tested at every level. The domain model itself never learns that a
database exists.

## Prerequisites

- Python 3.13 or newer, and {{ project_name }} installed
  (see [Getting started](../getting-started.md)).
- `pytest` to run the tests: `pip install pytest`. From chapter 4 on you also need
  the SQLAlchemy extra; chapter 4 shows the command.
- Some familiarity with Python dataclasses. No prior DDD knowledge is needed; the
  [glossary](../glossary.md) explains the vocabulary as it appears.

The tutorial uses standard-library **dataclasses**, so the domain chapters need no
extra dependency. [Chapter 1](modeling-the-domain.md) shows the attrs equivalent,
and the [FAQ](../faq/why-attrs.md) explains when you might prefer it.

## Chapters

**The domain**

1. [Modeling the domain](modeling-the-domain.md): identity, state and snapshot,
   and your first aggregate.
2. [Entities and value objects](entities-and-value-objects.md): order lines as
   inner entities, and `Money` as a value object.
3. [Aggregates and invariants](aggregates-and-invariants.md): commands, rules
   that must always hold, and domain events.

**Around the domain**

4. [Persistence mapping](persistence-mapping.md): describe the tables and write
   the mapper that translates between them and the aggregate.
5. [Repositories](repositories.md): ask for orders like a collection, without
   knowing about the database.
6. [Unit of work](unit-of-work.md): one transaction per use case, with events
   published after the commit.
7. [Testing](testing.md): test use cases without a database, and keep your fakes
   honest.

## How to follow along

- **Chapters 1 to 3**: code blocks are cumulative. Put them in one module,
  `shop/domain/order.py`, and let each chapter replace the classes it changes.
  Chapter 3 ends with the finished module so you can check your work.
- **Chapters 4 to 7**: every code block starts with the **file it belongs to**
  (shown above the block), and each file is complete as shown.
- Every chapter has a **Test it** section. Put those functions in the test files
  named there and run `pytest`; they should all pass at the end of each chapter.
- Chapters 4 to 6 also have a **Try it** section: a small script you run with
  `python scripts/<name>.py` from the project root, with its output shown.

This is the layout you end up with. Every folder under `shop` and `tests` also
needs an empty `__init__.py`:

```text
.
├── pytest.ini
├── scripts/
│   ├── try_mapping.py
│   ├── try_repository.py
│   └── try_unit_of_work.py
├── shop/
│   ├── application/
│   │   ├── place_order.py
│   │   └── ports.py
│   ├── domain/
│   │   └── order.py
│   └── infrastructure/
│       ├── mappers.py
│       ├── orm.py
│       ├── repositories.py
│       └── uow.py
└── tests/
    ├── conftest.py
    ├── fakes.py
    ├── test_contract.py
    ├── test_mapping.py
    ├── test_order.py
    ├── test_place_order.py
    ├── test_repository.py
    └── test_unit_of_work.py
```

For testing patterns beyond the tutorial, see the how-to guide
  [Test aggregates](../how-to/test-aggregates.md).
