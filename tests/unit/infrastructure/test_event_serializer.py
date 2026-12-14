from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time
from decimal import Decimal
from enum import Enum, StrEnum
from typing import Any
from uuid import UUID

import attrs
import pytest

from fast_ddd.infrastructure.event_serializer import JsonEventSerializer


class Color(Enum):
    RED = 1


class Mode(StrEnum):
    FAST = "fast"


@dataclass(frozen=True)
class Money:
    amount: Decimal
    currency: str


@dataclass(frozen=True)
class Event:
    event_type: str = "demo.v1"
    id: UUID = UUID(int=7)
    at: datetime = datetime(2030, 1, 2, 3, 4, 5, tzinfo=UTC)
    day: date = date(2030, 1, 2)
    clock: time = time(3, 4)
    color: Color = Color.RED
    mode: Mode = Mode.FAST
    price: Money = Money(Decimal("9.99"), "EUR")
    tags: tuple[str, ...] = ("a", "b")
    unique: frozenset[int] = frozenset({1})
    extra: dict[str, Any] = field(
        default_factory=lambda: {"n": None, "k": [1, 2.5, True]}
    )


def dump(event: Any) -> dict[str, Any]:
    return JsonEventSerializer().dump(event)


class TestDump:
    def test_every_supported_value_becomes_json_compatible(self) -> None:
        assert dump(Event()) == {
            "event_type": "demo.v1",
            "id": "00000000-0000-0000-0000-000000000007",
            "at": "2030-01-02T03:04:05+00:00",
            "day": "2030-01-02",
            "clock": "03:04:00",
            "color": 1,
            "mode": "fast",
            "price": {"amount": "9.99", "currency": "EUR"},
            "tags": ["a", "b"],
            "unique": [1],
            "extra": {"n": None, "k": [1, 2.5, True]},
        }

    def test_the_result_is_really_json(self) -> None:
        import json

        assert json.loads(json.dumps(dump(Event())))["price"]["currency"] == "EUR"

    def test_attrs_events_are_supported(self) -> None:
        @attrs.frozen
        class Attrs:
            event_type: str
            total: Decimal

        assert dump(Attrs("t", Decimal("1.50"))) == {"event_type": "t", "total": "1.50"}

    def test_non_string_mapping_keys_are_stringified(self) -> None:
        @dataclass(frozen=True)
        class Keyed:
            event_type: str
            by_id: dict[int, str]

        assert dump(Keyed("t", {1: "x"}))["by_id"] == {"1": "x"}

    def test_an_unsupported_value_is_rejected_instead_of_stored_unreadably(
        self,
    ) -> None:
        @dataclass(frozen=True)
        class Bad:
            event_type: str
            blob: bytes

        with pytest.raises(TypeError, match="bytes"):
            dump(Bad("t", b"x"))

    def test_an_event_must_be_a_model(self) -> None:
        class NotAModel:
            event_type = "x"

        with pytest.raises(TypeError, match="NotAModel"):
            dump(NotAModel())

    def test_a_scalar_is_not_an_event(self) -> None:
        with pytest.raises(TypeError, match="must be a dataclass or attrs instance"):
            dump("just a string")
