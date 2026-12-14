"""Default serializer for integration events: plain, JSON-compatible dicts.

It needs no third-party library. Projects that prefer another library (adaptix,
pydantic, ...) implement `EventSerializer` themselves and pass it to the outbox
writer instead.
"""

from collections.abc import Callable, Mapping
from datetime import date, datetime, time
from decimal import Decimal
from enum import Enum
from typing import Any
from uuid import UUID

from fast_ddd.application.ports.outbox import IntegrationEvent
from fast_ddd.domain.models import adapter_for

# (type, converter) pairs tried in order. Enum comes first because a `StrEnum`
# is also a `str` and must be stored as its value.
_SCALARS: tuple[tuple[type | tuple[type, ...], Callable[[Any], Any]], ...] = (
    (Enum, lambda value: value.value),
    (UUID, str),
    ((datetime, date, time), lambda value: value.isoformat()),
    (Decimal, str),
)


class JsonEventSerializer:
    """Converts dataclass and attrs events to JSON-compatible dictionaries.

    Supported values: `None`, `bool`, `int`, `float`, `str`, `Enum` (as its
    value), `UUID` and `Decimal` (as strings), `datetime`/`date`/`time` (as ISO
    8601 strings), mappings, lists, tuples, sets, and nested dataclass or attrs
    instances. Anything else raises `TypeError` instead of being stored in a
    form a consumer could not read.
    """

    def dump(self, event: IntegrationEvent) -> dict[str, Any]:
        """Return the event as a dictionary of JSON-compatible values.

        Raises:
            TypeError: If the event, or a value inside it, cannot be converted.
        """
        converted = self._convert(event)
        if not isinstance(converted, dict):
            raise TypeError(
                f"{type(event).__qualname__} must be a dataclass or attrs instance"
            )
        return converted

    def _convert(self, value: Any) -> Any:
        for kind, convert in _SCALARS:
            if isinstance(value, kind):
                return convert(value)
        if value is None or isinstance(value, (bool, int, float, str)):
            return value
        if isinstance(value, Mapping):
            return {str(key): self._convert(item) for key, item in value.items()}
        if isinstance(value, (list, tuple, set, frozenset)):
            return [self._convert(item) for item in value]
        return self._convert_model(value)

    def _convert_model(self, value: Any) -> dict[str, Any]:
        adapter = adapter_for(type(value))
        if adapter is None:
            raise TypeError(
                f"cannot serialize a value of type {type(value).__qualname__}"
            )
        return {
            f.name: self._convert(getattr(value, f.name))
            for f in adapter.fields(type(value))
        }
