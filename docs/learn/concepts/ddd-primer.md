# A DDD primer

Domain-Driven Design (DDD) is a way of building software around the **business it
serves**: its vocabulary, its rules, and the decisions it must get right. This page
introduces the handful of ideas {{ project_name }} is built on, in the order you meet
them. It is a primer, not a replacement for the books in the
[references](../references.md#references).

## Start with the language

The core of DDD is not a pattern but a habit: the people who know the business and the
people who write the code use **the same words**. If the business says an order is
"placed" and then "fulfilled", the code has `order.place()` and a `FULFILLED` status,
not `order.set_flag(3)`. That shared vocabulary is called the *ubiquitous language*,
and it is the best protection against software that quietly drifts away from what the
business actually does.

The rest of DDD gives that language a shape in code.

## Building blocks

**Entity.** Something with an **identity** that persists while its data changes. A
customer is the same customer after they change their address. Two entities are equal
when their ids are equal.

**Value object.** Something defined **only by its values**, with no identity: an amount
of money, a date range, an address. Two `Money(500, "EUR")` are interchangeable. Value
objects are immutable, and in this library they are plain frozen dataclasses.

**Aggregate.** A cluster of entities and value objects that is **changed as one unit**,
with one entity as its **root**. An order and its lines form an aggregate: nobody edits
a line directly, they ask the order, and the order makes sure its rules still hold
(at most one line per product, a placed order has lines). The aggregate is the
**consistency boundary**: inside it, the rules are always true.

**Invariant.** A rule that must hold whenever the aggregate is at rest. Aggregates are
responsible for protecting their invariants, which is why behavior lives *inside* them,
not in a service that pokes at their data.

**Domain event.** A fact that happened, named in the past tense: `OrderPlaced`. The
aggregate records it, and other parts of the system react to it.

**Repository.** Something that behaves like a **collection of aggregates**: you ask it
for an order, you add an order, you remove one. It hides how and where orders are
stored. There is one repository per aggregate root.

**Unit of work.** One business **transaction**. It tracks what was loaded and changed,
and either saves everything together or nothing.

## Layers

DDD keeps the business logic away from technical detail by layering the code, with
every dependency pointing **inwards**:

```text
   +----------------------------------------------------+
   |  infrastructure   databases, web, message brokers  |
   |   +------------------------------------------+     |
   |   |  application   use cases, orchestration  |     |
   |   |   +----------------------------------+   |     |
   |   |   |  domain   aggregates, rules,     |   |     |
   |   |   |           events                 |   |     |
   |   |   +----------------------------------+   |     |
   |   +------------------------------------------+     |
   +----------------------------------------------------+

   dependencies point inwards: infrastructure -> application -> domain
```

- The **domain** holds the business rules and knows nothing else. It is plain Python.
- The **application** layer holds the *use cases*: load an aggregate, tell it what to do,
  save the result. It describes what it needs (a repository, a unit of work) as
  interfaces called *ports*, and never names a database.
- The **infrastructure** layer implements those ports for a real technology (SQLAlchemy,
  a message broker). Swapping the database means swapping one layer.

This is why the library separates the interface from the implementation, for example
the `Repository` port and the `AlchemyRepository` adapter.

## How {{ project_name }} maps to this

| DDD idea | In the library |
|---|---|
| Entity, aggregate root | `Entity`, `Aggregate`, each with private **state** and a frozen **snapshot** |
| Value object | A frozen dataclass or attrs class |
| Invariant | `Aggregate.validate_invariants`, checked when a snapshot is taken |
| Domain event | `DomainEvent`, recorded with `record_event` |
| Repository | The `Repository` port, and `AlchemyRepository` for SQLAlchemy |
| Unit of work | The `UnitOfWork` port, and `AlchemyUnitOfWork` |
| Mapping between layers | `AggregateMapper` |

## Where to go next

- See the ideas in code, step by step: the [tutorial](../tutorial/index.md).
- How aggregates and entities are built here:
  [Entities and aggregates](entities-and-aggregates.md).
- Why the domain is kept apart from the database:
  [Active Record versus a domain model](active-record-vs-domain-model.md).
- Words you may want defined: the [glossary](../glossary.md).
