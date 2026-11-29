"""`Entity.refresh_from`: replace the state in place, keep the object and its events."""

from dataclasses import dataclass, field
from uuid import UUID, uuid4

import pytest

from fast_ddd.domain.aggregate import Aggregate
from fast_ddd.domain.entity import Entity
from fast_ddd.domain.events import DomainEvent
from fast_ddd.domain.flavors.dataclass_models import DataclassSnapshot, DataclassState


@dataclass(kw_only=True)
class LineState(DataclassState[int]):
    sku: str


@dataclass(frozen=True, kw_only=True)
class LineSnapshot(DataclassSnapshot[int]):
    sku: str


class Line(Entity[int, LineSnapshot, LineState]):
    pass


@dataclass(kw_only=True)
class BasketState(DataclassState[UUID]):
    owner: str
    lines: list[Line] = field(default_factory=list)


@dataclass(frozen=True, kw_only=True)
class BasketSnapshot(DataclassSnapshot[UUID]):
    owner: str
    lines: tuple[LineSnapshot, ...] = ()


@dataclass(frozen=True)
class Renamed(DomainEvent):
    basket_id: UUID


class Basket(Aggregate[UUID, BasketSnapshot, BasketState]):
    def rename(self, owner: str) -> None:
        self._state.owner = owner
        self.record_event(Renamed(basket_id=self.id))

    def validate_invariants(self) -> None:
        if not self._state.owner:
            raise ValueError("owner required")


def make(owner: str = "ann", *skus: str, id_: UUID | None = None) -> Basket:
    lines = tuple(LineSnapshot(id=i, sku=s) for i, s in enumerate(skus, 1))
    return Basket(BasketSnapshot(id=id_ or uuid4(), owner=owner, lines=lines))


class TestRefreshFrom:
    def test_state_is_replaced_in_place(self) -> None:
        basket = make("ann", "a")
        same_object = basket
        fresh = make("bob", "x", "y", id_=basket.id).to_snapshot()

        basket.refresh_from(fresh)

        assert basket is same_object
        assert basket.to_snapshot() == fresh

    def test_nested_entities_are_rebuilt_as_entities(self) -> None:
        basket = make("ann", "a")
        basket.refresh_from(make("ann", "x", "y", id_=basket.id).to_snapshot())

        assert [type(line) for line in basket._state.lines] == [Line, Line]
        assert [line._state.sku for line in basket._state.lines] == ["x", "y"]

    def test_pending_domain_events_are_kept(self) -> None:
        basket = make("ann")
        basket.rename("ann2")

        basket.refresh_from(make("bob", id_=basket.id).to_snapshot())

        events = basket.pull_domain_events()
        assert len(events) == 1
        assert isinstance(events[0], Renamed)
        assert events[0].basket_id == basket.id

    def test_a_plain_constructor_call_would_lose_the_events(self) -> None:
        # Documents why refresh_from exists: __init__ resets the events list.
        basket = make("ann")
        basket.rename("ann2")
        basket.__init__(make("bob", id_=basket.id).to_snapshot())

        assert basket.pull_domain_events() == []

    def test_invariants_are_not_validated(self) -> None:
        # The snapshot comes from storage; validation happens when writing.
        basket = make("ann")
        basket.refresh_from(BasketSnapshot(id=basket.id, owner=""))

        with pytest.raises(ValueError, match="owner required"):
            basket.to_snapshot()

    def test_a_snapshot_of_another_entity_is_rejected(self) -> None:
        basket = make("ann")

        with pytest.raises(ValueError, match="cannot refresh Basket"):
            basket.refresh_from(make("ann").to_snapshot())

    def test_a_wrong_snapshot_type_is_rejected(self) -> None:
        basket = make("ann")

        with pytest.raises(TypeError, match="expects a BasketSnapshot"):
            # pyrefly: ignore[bad-argument-type]
            basket.refresh_from(LineSnapshot(id=1, sku="a"))

    def test_works_on_plain_entities_too(self) -> None:
        line = Line(LineSnapshot(id=1, sku="a"))
        line.refresh_from(LineSnapshot(id=1, sku="b"))

        assert line._state.sku == "b"
