# Roadmap

Where {{ project_name }} is going. This is **direction, not a promise**: items move,
change or drop as real use shows what matters. Anything already shipped is in the
changelog.

## Planned

- **A document-database adapter (MongoDB, through Beanie).** The mapper, unit of work
  and outbox contracts are not tied to SQL, and the backend-independent parts already
  live apart from the SQLAlchemy adapter. MongoDB transactions need a replica set, so
  the adapter would require one.
- **Composite primary keys in the adapters.** Aggregate identities are single values
  today. The domain layer is ready for richer identities; the persistence adapters are
  not yet.

## Under consideration

- **More tested databases.** PostgreSQL and SQLite are tested. Other databases work
  for the basics and can be registered with their capabilities (see
  [Support another database](../learn/how-to/support-another-database.md)); a tested
  adapter for one more database, such as MySQL or MariaDB, would turn that guide into
  a built-in.
- **Replacing a unique value in one transaction.** Deleting a row and inserting a
  new one with the same unique value currently fails, because writes run inserts,
  then updates, then deletes. A per-aggregate opt-in that deletes first would cover
  it; the design is described in [Control the order of writes](../learn/how-to/control-flush-order.md#limits).
- **Dependency order inside one table.** Self-referencing tables are written without
  dependency order, which matters for deleting a tree of aggregates.
- **An event bus.** The unit of work hands events to any publisher with
  `publish_all`. Whether the library should also ship a bus, with back-pressure and
  retry policies, is open.

## Known limits

These are deliberate choices today and are documented where they apply:

- The persistence layer is **async only**.
- The outbox guarantees **at-least-once** delivery and no global order
  ([Events and the outbox](../learn/concepts/events-and-the-outbox.md)).
- The in-process publisher gives **no guarantee** across a crash; use the outbox when
  an announcement must not be lost.

## Have a use case?

If one of these matters to you, or something is missing, open an issue and describe
the situation you are in. A real use case moves an item up faster than anything else.
