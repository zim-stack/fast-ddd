# Persistence

This page explains how an aggregate gets into a database and back, and why the
persistence layer is built the way it is. It does not walk through the code (the
[tutorial](../tutorial/persistence-mapping.md) does) or solve a task (the
[how-to guides](../how-to/use-with-sqlalchemy.md) do). It is here so that the design
makes sense to you.

## The pipeline

An aggregate never meets the database. Between them sit four pieces, each with one
job:

```text
 your code        repository          mapper            ORM class         database
 ---------        ----------          ------            ---------         --------
 Order  <------>  OrderRepository <-> OrderMapper  <->  OrderORM   <->   orders table
 (rules)          (collection,        (translates)      (describes        order_lines
                   tracking)                             the tables)      ...
```

- The **aggregate** holds the business rules.
- The **mapper** translates between an aggregate and its ORM objects. It is the only
  code that knows both.
- The **ORM classes** (SQLAlchemy models) describe tables and relationships.
- The **repository** is what the application talks to. It loads and adds aggregates,
  remembers what it handed out, and uses the mapper and the ORM to do the work.

A **unit of work** surrounds all of this and decides when to write. The next section
explains why the mapper works on whole aggregates.

## Why the mapper works on aggregates

A mapper has three methods: read an aggregate from a stored object, build a new stored
object from an aggregate, and update an existing stored object in place. All three speak
in **aggregates**, not in snapshots.

Why not simply map snapshots and let the library build aggregates? Because the stored
form of an aggregate is often **not one row**. An order is a row plus a row per line; an
aggregate with inner entities spans tables. Deciding how a snapshot's nested lines become
child rows, and how an *update* should create, change and delete those rows, is
**application knowledge** the library cannot guess. So the mapper stays at the level
where you can express it, and uses the aggregate's public surface:

- It **reads** by building a snapshot from the stored data and handing it to the
  aggregate's constructor.
- It **writes** from `aggregate.to_snapshot()`, so it never touches private state.

For the simple case where an aggregate *is* one row, the library derives the mapper for
you (a *flat* mapper). Anything with inner entities, relationships or values spread over
columns is yours to write, deliberately.

## Loading and tracking

When a repository loads an order it does four things:

1. Runs the query and gets ORM objects.
2. Asks the mapper to turn them into an aggregate.
3. **Registers** the aggregate with the unit of work's *identity map*.
4. Remembers a **baseline snapshot** of the aggregate as it was loaded.

The **identity map** guarantees *one object per row inside a transaction*. Ask for the
same order twice and you get the same Python object, so two parts of a use case cannot
end up editing two diverging copies. It is keyed by the id **within a table**, not by id
alone, so an `Order(1)` and a `Candidate(1)` never collide. For polymorphic tables the
key uses the **base** ORM class, because a row's concrete type is not known until it has
been mapped.

## Detecting changes

You never tell the library that an aggregate changed. At commit it compares each loaded
aggregate's **current snapshot with its baseline** and writes only those that differ.

There are other ways to find changes (a "dirty" flag on every setter, or proxy objects
that intercept attribute assignment). Comparing snapshots was chosen because:

- The aggregate needs **no special machinery**: private state and plain methods are
  enough, and any way of changing it (a new field, a child entity) is detected.
- Snapshots are **frozen and compare by value**, so the comparison is exact.
- Merely **reading** an aggregate costs nothing: no write, no version bump, no
  validation.

The cost is one snapshot per loaded aggregate, taken at load and again at commit.

!!! note "Reading never validates, writing always does"
    Taking a snapshot to *compare* does not check invariants, but taking one to *write*
    (`to_snapshot()` in the mapper) does. So reading an aggregate whose stored data
    breaks a rule added later does not fail; trying to **save** it does. That is what
    you want: old data stays readable, and bad data cannot be written.

## Writing

When the unit of work commits, it walks what it tracked:

- **New** aggregates (`add`) get their stored objects built by the mapper, at that
  moment. That is why you can change an aggregate after `add()` and the final state is
  what is stored.
- **Loaded** aggregates that changed are updated in place through the mapper.
- **Removed** aggregates (`remove`) have their stored objects deleted.

It writes in an order that respects foreign keys (see
[Transactions and consistency](transactions-and-consistency.md)).

## Identity is chosen by the domain

Primary keys are **not** generated by the database. The domain creates the id (a `uuid4`
in the tutorial) before the aggregate exists, so the aggregate has its identity from the
first moment and never has to be saved just to find out what it is. Integer ids can come
from a database *sequence* through the repository's `next_id()`, which still lets the
domain have the id before the insert. The cost is that an id is known **before** the row
exists, so uniqueness is enforced by the database at write time.

## Versions and conflicts

Every aggregate root carries a `version`. The unit of work bumps it **once per changed
aggregate**, including when only a child row changed, and a write based on an older
version fails. The next page, [Transactions and
consistency](transactions-and-consistency.md#concurrent-edits), explains why the version
covers the whole aggregate.

## The async constraints

The persistence layer is async-only, and that shapes the models:

- **No implicit I/O.** A lazy-loaded relationship would query the database at an
  arbitrary attribute access, which async code cannot do. So relationships are
  `lazy="raise"` (an accidental access fails loudly) and the repository loads what it
  needs up front with loader options such as `selectinload`.
- **Polymorphic loading must be eager** (`polymorphic_load="selectin"`) for the same
  reason.
- **Validation is lazy.** Because SQLAlchemy only configures its mappers once every model
  is imported, a repository checks its configuration on first use, not at class
  definition. Call `validate()` at start-up to check early.

## Related

- [Active Record versus a domain model](active-record-vs-domain-model.md) for why the
  domain and the tables are separate classes.
- [Map an aggregate to an ORM class](../how-to/map-aggregate-to-orm.md) for the three ways
  to get a mapper.
- [Transactions and consistency](transactions-and-consistency.md) for what happens
  around the write.
