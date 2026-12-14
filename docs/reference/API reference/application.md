# Application
The application layer: the *ports* (interfaces) that use cases depend on, and the errors
adapters raise to them. Nothing here names a database. The adapters that implement these
ports are in [Infrastructure](infrastructure/index.md).

## Repository port
What a use case may ask of a collection of aggregates.

::: fast_ddd.application.ports.repository
    options:
        heading_level: 3

## Unit of work port
One business transaction, and the factory that creates it.

::: fast_ddd.application.ports.uow
    options:
      heading_level: 3

## Errors raised by adapters
See also the [errors reference](../errors.md).

::: fast_ddd.application.ports.exceptions
    options:
      heading_level: 3

## Event publisher port
Where committed domain events are handed.

::: fast_ddd.application.ports.event_publisher
    options:
      heading_level: 3

## Outbox ports
The transactional outbox: records, repository, mapper and publisher.

::: fast_ddd.application.ports.outbox
    options:
        heading_level: 3

## Application errors

::: fast_ddd.application.exceptions
    options:
        heading_level: 3

## Application events

::: fast_ddd.application.events
    options:
      heading_level: 3
