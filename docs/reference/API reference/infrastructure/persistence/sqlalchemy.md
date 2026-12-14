# SQLAlchemy
The async SQLAlchemy adapters. Requires `pip install "fast-ddd[sqlalchemy]"`. For a guided
setup see [Use with SQLAlchemy](../../../../learn/how-to/use-with-sqlalchemy.md), and for what
each database supports see [Database support](../../../database-support.md).

## Unit of work
The unit of work and its factory.

::: fast_ddd.infrastructure.persistence.sqlalchemy.alchemy_uow
    options:
      heading_level: 3

## Repository
The repository base class.

::: fast_ddd.infrastructure.persistence.sqlalchemy.alchemy_repository
    options:
        heading_level: 3

## Mappers
The derived mapper for flat aggregates, and the adapter applied automatically.

::: fast_ddd.infrastructure.persistence.sqlalchemy.mapper
    options:
        heading_level: 3

## ORM Model building blocks
Mixins for keys and versions, and the naming convention.

::: fast_ddd.infrastructure.persistence.sqlalchemy.orm
    options:
        heading_level: 3
        show_labels: false
        separate_signature: true

## Column types

::: fast_ddd.infrastructure.persistence.sqlalchemy.types
    options:
      heading_level: 3

## Flush ordering
The order in which a unit of work writes aggregates.

::: fast_ddd.infrastructure.persistence.sqlalchemy.flush_order
    options:
      heading_level: 3

## Outbox storage

::: fast_ddd.infrastructure.persistence.sqlalchemy.outbox
    options:
      heading_level: 3

## Database dialects
What each database supports, and how to register another.

::: fast_ddd.infrastructure.persistence.sqlalchemy.dialects
    options:
      heading_level: 3

## Error translation

::: fast_ddd.infrastructure.persistence.sqlalchemy.errors
    options:
      heading_level: 3
