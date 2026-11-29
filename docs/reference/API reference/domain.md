# Domain

## Data models

### Attrs flavor

::: fast_ddd.domain.flavors.attrs_models
    options:
        heading_level: 4

### Dataclass flavor

::: fast_ddd.domain.flavors.dataclass_models
    options:
        heading_level: 4
        filters:
            - "!^_[^_]"
            - "!^__setattr__$"
            - "!^__delattr__$"

## Entity

::: fast_ddd.domain.entity
    options:
        heading_level: 3
        filters:
            - "!^_[^_]"
            - "!^__getattr__$"

## Aggregate

::: fast_ddd.domain.aggregate
    options:
        heading_level: 3

## Exceptions

::: fast_ddd.domain.exceptions
    options:
        heading_level: 3
