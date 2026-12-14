# Persistence
The persistence layer without a database dependency: how an aggregate is translated to a
stored form, how a unit of work tracks and commits, and the tooling to test all of it. The
SQLAlchemy adapters that complete it are in [SQLAlchemy](sqlalchemy.md). For the design see
[Persistence](../../../../learn/concepts/persistence.md).

## Mappers
How an aggregate becomes a stored object and back.

::: fast_ddd.infrastructure.persistence.mapper
    options:
        heading_level: 3

## Unit of work base
The lifecycle, the commit sequence and event delivery, independent of the database.

::: fast_ddd.infrastructure.persistence.uow_base
    options:
      heading_level: 3

## Identity map
The aggregates a unit of work tracks, and how changes are detected.

::: fast_ddd.infrastructure.persistence.uow_identity_map
    options:
      heading_level: 3

## Outbox writer
Turns domain events into outbox records.

::: fast_ddd.infrastructure.persistence.outbox
    options:
      heading_level: 3

## Outbox relay
Publishes what the outbox holds.

::: fast_ddd.infrastructure.persistence.outbox_relay
    options:
      heading_level: 3

## Errors

::: fast_ddd.infrastructure.persistence.exceptions
    options:
        heading_level: 3

## Testing tools
An in-memory repository and a mapper round-trip check.

::: fast_ddd.infrastructure.persistence.testing
    options:
        heading_level: 3
