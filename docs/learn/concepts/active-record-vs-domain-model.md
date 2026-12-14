# Active Record versus a domain model

Most web frameworks teach you to model data with a class that **is** a database row:
the object has the columns as attributes, and knows how to save itself. Django's ORM
works this way, and so does SQLAlchemy's declarative style when you put behavior on
the model. {{ project_name }} takes the opposite route, and this page explains the
trade-off honestly.

## Two ways to model the same thing

In the **Active Record** pattern one class does three jobs: it describes a table, it
holds business data, and it saves itself.

```text
   Active Record                        Domain model + mapper

   +---------------------+              +-------------+        +----------------+
   |  Order              |              |   Order     |        |   OrderORM     |
   |  - columns          |              |  - rules    | <----> |  - columns     |
   |  - business rules   |              |  - events   | mapper |  - relations   |
   |  - save() / load()  |              +-------------+        +----------------+
   +---------------------+              business (no DB)       table description
```

In a **domain model** with a **data mapper**, the business class (`Order`) has only
rules and events. A separate class describes the table (`OrderORM`), and a *mapper*
translates between the two. Martin Fowler describes both patterns in
[Patterns of Enterprise Application Architecture](../references.md#references).

## What Active Record is good at

It is the right choice more often than DDD enthusiasts admit:

- **It is little code.** One class per table, and the framework does the rest.
- **It is fast to build and easy to learn.** Forms, admin screens and serializers can
  be generated from the model.
- **It matches CRUD.** If the application mostly creates, reads, updates and deletes
  records, the model *is* the table, and an extra layer adds nothing.

If your service is mostly CRUD, use it. The [trade-offs page](when-not-to-use-this.md)
says so plainly.

## Where it starts to hurt

The pattern strains when the business logic is **richer than the table**:

- **Rules end up in the wrong place.** With one class doing everything, rules spread
  across views, serializers, signals and the model, and no one place guarantees they
  hold.
- **Every test needs a database**, or a heavy fake of one, because the object cannot be
  created without the machinery that stores it.
- **The schema leaks into the model.** A column rename, a split table or a denormalised
  field forces changes in code that should only care about business rules.
- **The object can be in states the business forbids**, because nothing stops code from
  assigning attributes directly.

## What the library does instead

The aggregate is a plain Python class with **private state** and public behavior. It
never learns that a database exists, and it cannot be put into an invalid state from the
outside: you change it through its commands, and the rules are checked.

Three pieces keep the separation affordable:

1. **State and snapshot.** The aggregate keeps a private, mutable *state*. When it needs
   to describe itself to the outside (for storage, for another layer) it hands out a
   frozen *snapshot*. The snapshot is the **contract** between the domain and everything
   else, so storage never reaches into private data.
2. **A mapper per aggregate.** The mapper is the only code that knows both sides. When
   the table changes, you change the mapper; when a rule changes, you change the
   aggregate.
3. **Repositories and a unit of work** that do the tedious parts: loading, tracking what
   changed, and writing only that.

## What it costs

Be clear about the price:

- **More classes.** An aggregate, its state, its snapshot, an ORM class, and a mapper,
  where Active Record has one class.
- **More code to write**, mostly the mapper, though a *flat* aggregate can use a mapper
  the library derives for you (see
  [Map an aggregate to an ORM class](../how-to/map-aggregate-to-orm.md)).
- **No free admin or form generation**, because the business class is not a table
  description.
- **A discipline to learn.** Teams new to the pattern take time to get used to asking the
  aggregate instead of changing fields.

The bet is that, for a domain with real rules, this pays for itself in code that is
easier to change and to test. For a thin layer over a table it does not, and you should
not pay.

## Related

- [Persistence](persistence.md) for how the mapper, the repository and the unit of work
  fit together.
- [Entities and aggregates](entities-and-aggregates.md) for state and snapshots.
- [Motivation](../../about/motivation.md) for why this library exists.
