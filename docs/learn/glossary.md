# Glossary

Short definitions of the terms used across these docs, with links to where they
are explained in context.

### Active Record

A pattern where a model class corresponds to a database row and saves itself.
Django, Tortoise, Peewee, Piccolo ORMs work this way. It is simple and works well for
CRUD, and it ties the domain model to the schema. See
[Active Record versus a domain model](concepts/active-record-vs-domain-model.md)
and [Motivation](../about/motivation.md).

### Adapter

The implementation of a [port](#port) for a real technology, such as
`AlchemyRepository` for SQLAlchemy. Swapping the technology means swapping the
adapter; the application does not change.

### Aggregate

A cluster of objects (an [aggregate root](#aggregate-root) and its
[inner entities](#inner-entity) and [value objects](#value-object)) that is
treated as one unit for changes. It is a **consistency boundary**: the
[invariants](#invariant) of the whole cluster hold every time the aggregate is
saved. In {{ project_name }}, `Aggregate` is a base class built from and
producing a [snapshot](#snapshot). See
[Entities and aggregates](concepts/entities-and-aggregates.md) and the
[tutorial](tutorial/aggregates-and-invariants.md).

### Aggregate root

The one object through which the outside world reaches an aggregate. Everything
else in the cluster is reached through it, and only the root is loaded and saved
directly. In an order with lines, the order is the root.

### Anemic domain model

A model whose objects are little more than data holders, with the business logic
living in separate services. {{ project_name }} pushes behavior into the
aggregate instead. See [Motivation](../about/motivation.md).

### Data Mapper

A pattern that keeps domain objects and the database independent by putting the
mapping between them in a separate layer. In {{ project_name }} that layer is the
[mapper](#mapper). See
[Map an aggregate to an ORM class](how-to/map-aggregate-to-orm.md).

### Domain error

An exception that signals a broken business rule, as opposed to a bug. Giving
rule violations their own type lets callers handle them deliberately. See the
[tutorial](tutorial/entities-and-value-objects.md).

### Domain event

An immutable fact, in the past tense, that an aggregate records when something
business-relevant happens (`OrderPlaced`). Events derive from `DomainEvent`, which
gives each one an `event_id` and an `occurred_at` timestamp. Aggregates record events
with `record_event()` and hand them out with `pull_domain_events()`. The unit of work
publishes them after the commit. See
[Aggregates and invariants](tutorial/aggregates-and-invariants.md) and
[Events and the outbox](concepts/events-and-the-outbox.md).

### Entity

An object defined by its **identity**, not its values. It can change over time
and remain the same entity. Two entities are equal when they share an
[identity space](#identity-space) and an `id`, whatever their other fields hold.

### Flat aggregate

An aggregate whose snapshot fields map one-to-one to the columns of a single table,
with no inner entities. The library can derive its [mapper](#mapper) from the two
classes. See [Map an aggregate to an ORM class](how-to/map-aggregate-to-orm.md).

### Identity

The `id` that makes an [entity](#entity) the same thing over time. It must not be
`None`, must be hashable, and cannot be reassigned.

### Identity map

The registry, inside one [unit of work](#unit-of-work), of the aggregates it loaded
or added. It guarantees one object per stored row, and remembers each loaded
aggregate's snapshot so that changes are found by comparison. See
[Persistence](concepts/persistence.md).

### Identity space

The set of classes whose entities can be equal to each other. Each concrete
aggregate or entity class is its own identity space, and a subclass of a
concrete class shares its parent's. An `abstract` base class is not an identity
space. So a `Candidate` and a `Recruiter` with the same `id` are different
aggregates.

### Inner entity

An [entity](#entity) that lives inside an [aggregate](#aggregate) and is only
reached through its root, such as an order line. Its `id` is only unique within
its aggregate.

### Integration event

A message published **to other systems**, as opposed to a [domain event](#domain-event),
which stays inside the service. It is a published contract and is versioned
(`OrderPlacedV1`). See [Events and the outbox](concepts/events-and-the-outbox.md).

### Invariant

A rule that must be true whenever the aggregate is stored, such as "a placed
order has at least one line". An aggregate checks its invariants in
`validate_invariants()`, which runs before every snapshot. See
[Aggregates and invariants](tutorial/aggregates-and-invariants.md).

### Mapper

The class that translates between an aggregate and its stored form (the ORM
objects): read a stored object into an aggregate, build a new stored object, and
update an existing one. It reads and writes through [snapshots](#snapshot), never
private state. See the [tutorial](tutorial/persistence-mapping.md) and
[Persistence](concepts/persistence.md).

### Optimistic locking

Detecting conflicting edits by a **version number** instead of a lock: a write that
was based on an older version fails with `ConcurrencyError`. The version covers the
whole aggregate. See [Handle concurrent updates](how-to/handle-concurrency.md).

### Outbox

A table written in the **same transaction** as a change, holding the events that
other systems must hear about. A [relay](#relay) publishes them afterwards, so a
committed change is never announced late or not at all, and a rolled-back one never
is. Delivery is at-least-once. See
[Events and the outbox](concepts/events-and-the-outbox.md) and
[Use the transactional outbox](how-to/use-the-outbox.md).

### Persistence ignorance

The domain model knows nothing about how it is stored: no tables, sessions or
SQL. It is what lets you test business rules without a database.

### Pessimistic locking

Preventing conflicts by locking the aggregate's row while it is being changed, so a
second writer waits. `get_by_id_for_update` does it, on databases that have row
locks. See [Handle concurrent updates](how-to/handle-concurrency.md).

### Port

An interface that the application layer depends on and that infrastructure
implements, such as the `Repository` and `UnitOfWork` ports. It lets use cases be
written, and tested, without naming a database. See the [DDD primer](concepts/ddd-primer.md).

### Relay

The process that reads undispatched [outbox](#outbox) records and publishes them to
a broker, then marks them dispatched. The library provides one batch,
`relay_once`; running it is up to you.

### Repository

An abstraction that lets the application load and save aggregates as if they were
an in-memory collection. It deals in aggregates and hides the storage. It is a
[port](#port), implemented by an [adapter](#adapter) such as `AlchemyRepository`.
See the [tutorial](tutorial/repositories.md).

### Snapshot

A frozen, deeply immutable copy of an entity's state. It is what you persist,
publish or hand to other layers, and what an aggregate is rebuilt from.
Snapshots compare by value, unlike entities. See
[Modeling the domain](tutorial/modeling-the-domain.md).

### State

The mutable working data of an entity, private to it as `_state`. Outside code
changes it only through the entity's methods.

### State-only field

A state field that is not part of the snapshot. It needs a default and is reset
to it whenever the entity is rebuilt, so it suits transient or derived data.

### Structural class

A state or snapshot class that does not derive from the library's base classes.
It is an attrs class or dataclass with an `id` field, and any snapshot must be
frozen. See [Base classes or structural classes?](faq/state-base-vs-structural.md).

### Transient error

A failure that may disappear if the whole use case is run again, such as a
`ConcurrencyError`. It derives from `TransientError` and has `retryable = True`. The
library never retries by itself. See [Errors](../reference/errors.md).

### Unit of Work

One business transaction. It tracks what was loaded and changed, and commits it all
together or not at all. In {{ project_name }} it is **single-use**, creates and closes
its own session, commits when its `async with` block ends normally and rolls back when
it raises. See the [tutorial](tutorial/unit-of-work.md) and
[Why a unit of work is single-use](faq/why-single-use-unit-of-work.md).

### Value object

An object defined by its **values**, with no identity. It is immutable, and two
with equal values are interchangeable (`Money(100, "EUR")`). See
[Entities and value objects](tutorial/entities-and-value-objects.md).

### Version

The number stored with an aggregate root that [optimistic locking](#optimistic-locking)
checks. It goes up once per changed aggregate, including when only an inner entity
changed.
