# Domain
The domain layer: the building blocks for entities and aggregates, domain events, and the
optional base classes for states and snapshots. It has no dependency on any other layer.
For how these fit together see [Entities and aggregates](../../learn/concepts/entities-and-aggregates.md).

## Entity
The base of every entity: identity, private state, and frozen snapshots.

::: fast_ddd.domain.entity
    options:
        heading_level: 3

## Aggregate
An entity that is a consistency boundary, records domain events, and validates invariants.

::: fast_ddd.domain.aggregate
    options:
        heading_level: 3

## Events

::: fast_ddd.domain.events
    options:
      heading_level: 3

## Errors

::: fast_ddd.domain.exceptions
    options:
        heading_level: 3


## Data models

### attrs flavor
Optional base classes for states and snapshots, using attrs. Requires `pip install "fast-ddd[attrs]"`.

::: fast_ddd.domain.flavors.attrs_models
    options:
        heading_level: 4

### dataclass flavor
Optional base classes for states and snapshots, using standard-library dataclasses.

::: fast_ddd.domain.flavors.dataclass_models
    options:
        heading_level: 4
