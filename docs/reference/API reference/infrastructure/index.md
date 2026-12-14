# Infrastructure
Adapters that implement the application's ports for real technologies. Persistence is the
largest part and has its own pages:

- [Persistence](persistence/index.md): the parts that do not depend on a database (mappers,
  the unit of work base, the identity map, the outbox, test tooling).
- [SQLAlchemy](persistence/sqlalchemy.md): the async SQLAlchemy adapters.

## Event serialization
The default serializer for integration events.

::: fast_ddd.infrastructure.event_serializer
    options:
      heading_level: 3

## Errors

::: fast_ddd.infrastructure.exceptions
    options:
        heading_level: 3
