"""FlatAggregateMapper: the optional auto-mapper for trivial aggregates."""

import types
from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from sqlalchemy import ForeignKey, String, TypeDecorator, Uuid
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from unit.persistence.sqlalchemy.models import TokenORM

from fast_ddd.domain.aggregate import Aggregate
from fast_ddd.domain.flavors.dataclass_models import DataclassSnapshot, DataclassState
from fast_ddd.infrastructure.persistence.sqlalchemy.mapper import FlatAggregateMapper
from fast_ddd.infrastructure.persistence.sqlalchemy.orm import (
    UuidPrimaryKey,
    VersionedMixin,
)
from fast_ddd.infrastructure.persistence.testing import assert_mapper_round_trip

from ..domain_models import Token, TokenSnapshot
from .models import (
    CandidateMapper,
    InvoiceMapper,
    ReceiptMapper,
    RecruiterMapper,
    TokenMapper,
)


def make_token() -> Token:
    return Token(
        TokenSnapshot(
            id=uuid4(), user_id=uuid4(), token="secret", expires_at=datetime(2030, 1, 1)
        )
    )


class TestDerivation:
    def test_the_classes_come_from_the_type_arguments(self) -> None:
        assert TokenMapper.aggregate_cls is Token
        assert TokenMapper.orm_cls.__name__ == "TokenORM"

    def test_the_mapping_plan_covers_every_snapshot_field(self) -> None:
        plan = TokenMapper._plan_for()

        assert [p.name for p in plan] == ["id", "user_id", "token", "expires_at"]
        assert all(p.name == p.target for p in plan)

    def test_validation_is_cached(self) -> None:
        assert TokenMapper._plan_for() is TokenMapper._plan_for()

    def test_orm_only_columns_with_defaults_are_fine(self) -> None:
        # created_at is not in the snapshot but has defaults; version is exempt.
        TokenMapper.validate()

    def test_polymorphic_children_map_inherited_columns(self) -> None:
        # `name` lives on the base table, `kind` is the discriminator (exempt).
        assert {p.name for p in CandidateMapper._plan_for()} == {
            "id",
            "name",
            "resume_url",
        }
        assert {p.name for p in RecruiterMapper._plan_for()} == {
            "id",
            "name",
            "company",
        }

    def test_value_object_ids_map_through_their_column_type(self) -> None:
        assert {p.name for p in ReceiptMapper._plan_for()} == {"id", "amount"}

    def test_validation_runs_on_first_use_not_at_class_definition(self) -> None:
        # Definition must not touch SQLAlchemy's mapper configuration: not every
        # model is imported yet when a mapper class is declared.
        class Other(DeclarativeBase):
            pass

        class Row(UuidPrimaryKey, VersionedMixin, Other):
            __tablename__ = "rows"

        class Lazy(
            FlatAggregateMapper[Token, Row]
        ):  # does not fit, but defining is fine
            pass

        with pytest.raises(TypeError, match="cannot map Token"):
            Lazy()


def bad_model(**columns: Any) -> type:
    class Other(DeclarativeBase):
        pass

    attrs: dict[str, Any] = {"__tablename__": "rows", **columns}
    return type("Row", (UuidPrimaryKey, VersionedMixin, Other), attrs)


def flat_mapper(
    aggregate_cls: type, orm_cls: type, **attributes: Any
) -> type[FlatAggregateMapper[Any, Any]]:
    """Build a flat mapper class for an ORM class that is created inside the test.

    The type arguments are variables, which a type checker cannot see as types,
    hence the one deliberate suppression here instead of one per test.
    """
    base = FlatAggregateMapper[
        aggregate_cls, orm_cls
    ]  # pyrefly: ignore[invalid-annotation]
    return types.new_class(
        "DynamicMapper", (base,), exec_body=lambda ns: ns.update(attributes)
    )


def token_columns() -> dict[str, Any]:
    return {
        "user_id": mapped_column(Uuid()),
        "token": mapped_column(String(64)),
        "expires_at": mapped_column(String(64)),
        "__annotations__": {
            "user_id": Mapped[UUID],
            "token": Mapped[str],
            "expires_at": Mapped[datetime],
        },
    }


class TestRejections:
    def test_a_snapshot_field_without_a_column_is_reported(self) -> None:
        cols = token_columns()
        del cols["token"]
        cols["__annotations__"].pop("token")

        Bad = flat_mapper(Token, bad_model(**cols))

        with pytest.raises(
            TypeError, match="snapshot field 'token' has no column 'token'"
        ):
            Bad.validate()

    def test_every_problem_is_listed_at_once(self) -> None:
        cols = token_columns()
        for k in ("token", "expires_at"):
            del cols[k]
            cols["__annotations__"].pop(k)

        Bad = flat_mapper(Token, bad_model(**cols))

        with pytest.raises(TypeError) as info:
            Bad.validate()

        assert "'token'" in str(info.value) and "'expires_at'" in str(info.value)
        assert "Write an AggregateMapper by hand" in str(info.value)

    def test_a_stored_column_that_cannot_be_filled_is_reported(self) -> None:
        cols = token_columns()
        cols["extra"] = mapped_column(String(10))  # not nullable, no default
        cols["__annotations__"]["extra"] = Mapped[str]

        Bad = flat_mapper(Token, bad_model(**cols))

        with pytest.raises(TypeError, match="column 'extra' has no snapshot field"):
            Bad.validate()

    def test_nullable_and_defaulted_extra_columns_are_accepted(self) -> None:
        cols = token_columns()
        cols["maybe"] = mapped_column(String(10), nullable=True)
        cols["defaulted"] = mapped_column(String(10), default="x")
        cols["__annotations__"].update(
            {"maybe": Mapped[str | None], "defaulted": Mapped[str]}
        )

        Fine = flat_mapper(Token, bad_model(**cols))

        Fine.validate()

    def test_a_relationship_is_rejected(self) -> None:
        class Other(DeclarativeBase):
            pass

        class Parent(Other):
            __tablename__ = "parents"
            id: Mapped[int] = mapped_column(primary_key=True)

        class Row(UuidPrimaryKey, VersionedMixin, Other):
            __tablename__ = "rows"
            user_id: Mapped[UUID] = mapped_column(Uuid())
            token: Mapped[str] = mapped_column(String(64))
            expires_at: Mapped[datetime]
            parent_id: Mapped[int] = mapped_column(ForeignKey("parents.id"))
            parent: Mapped[Parent] = relationship()

        class Bad(FlatAggregateMapper[Token, Row]):
            field_map = {"user_id": "parent"}

        with pytest.raises(TypeError, match="maps to a relationship or composite"):
            Bad.validate()

    def test_field_map_must_name_real_snapshot_fields(self) -> None:
        Bad = flat_mapper(
            Token, bad_model(**token_columns()), field_map={"nope": "token"}
        )

        with pytest.raises(TypeError, match="'nope', which is not a snapshot field"):
            Bad.validate()


@dataclass(frozen=True)
class Money:
    amount: int


@dataclass(kw_only=True)
class BagState(DataclassState[UUID]):
    tags: tuple[str, ...] = ()
    price: Money = Money(0)


@dataclass(frozen=True, kw_only=True)
class BagSnapshot(DataclassSnapshot[UUID]):
    tags: tuple[str, ...] = ()
    price: Money = Money(0)


class Bag(Aggregate[UUID, BagSnapshot, BagState]):
    pass


class TagsType(TypeDecorator[tuple[str, ...]]):
    impl = String
    cache_ok = True

    def process_bind_param(self, value: Any, dialect: Any) -> Any:
        return None if value is None else ",".join(value)

    def process_result_value(self, value: Any, dialect: Any) -> Any:
        return None if value is None else tuple(value.split(",")) if value else ()


class PriceType(TypeDecorator[Money]):
    impl = String
    cache_ok = True

    def process_bind_param(self, value: Any, dialect: Any) -> Any:
        return None if value is None else str(value.amount)

    def process_result_value(self, value: Any, dialect: Any) -> Any:
        return None if value is None else Money(int(value))


class TestContainersAndValueObjects:
    def bag_model(self, tags_type: Any, price_type: Any) -> type:
        class Other(DeclarativeBase):
            pass

        class Row(UuidPrimaryKey, VersionedMixin, Other):
            __tablename__ = "bags"
            tags: Mapped[tuple[str, ...]] = mapped_column(tags_type)
            price: Mapped[Money] = mapped_column(price_type)

        return Row

    def test_a_container_needs_a_converting_column_type(self) -> None:
        Row = self.bag_model(String(64), PriceType())

        class Bad(FlatAggregateMapper[Bag, Row]):  # type: ignore
            pass

        with pytest.raises(
            TypeError, match="'tags' holds a container or a value object"
        ):
            Bad.validate()

    def test_a_value_object_needs_a_converting_column_type(self) -> None:
        Row = self.bag_model(TagsType(), String(64))

        class Bad(FlatAggregateMapper[Bag, Row]):  # type: ignore
            pass

        with pytest.raises(
            TypeError, match="'price' holds a container or a value object"
        ):
            Bad.validate()

    def test_with_converting_types_the_aggregate_round_trips(self) -> None:
        Row = self.bag_model(TagsType(), PriceType())

        class Fine(FlatAggregateMapper[Bag, Row]):  # type: ignore
            pass

        bag = Bag(BagSnapshot(id=uuid4(), tags=("a", "b"), price=Money(9)))
        assert_mapper_round_trip(Fine(), bag)


class RecordingRow:
    """Stands in for a stored object, recording which attributes were assigned."""

    assigned: list[str]  # type checking only

    def __init__(self, **values: Any) -> None:
        object.__setattr__(self, "assigned", [])
        for k, v in values.items():
            object.__setattr__(self, k, v)

    def __setattr__(self, name: str, value: Any) -> None:
        self.assigned.append(name)
        object.__setattr__(self, name, value)


def as_orm(row: RecordingRow) -> TokenORM:
    """RecordingRow stands in for TokenORM; the mapper only assigns attributes."""
    return cast(TokenORM, row)


class TestRuntime:
    def test_a_flat_aggregate_round_trips(self) -> None:
        assert_mapper_round_trip(TokenMapper(), make_token())

    def test_a_flat_mapper_for_an_int_id_aggregate(self) -> None:
        from ..domain_models import Invoice, InvoiceSnapshot

        assert_mapper_round_trip(
            InvoiceMapper(), Invoice(InvoiceSnapshot(id=7, number="A-1"))
        )

    def test_updating_assigns_only_values_that_changed(self) -> None:
        token = make_token()
        snapshot = token.to_snapshot()
        row = RecordingRow(
            id=snapshot.id,
            user_id=snapshot.user_id,
            token="old",
            expires_at=snapshot.expires_at,
        )

        TokenMapper().update_orm_from_agg(as_orm(row), token)

        assert row.assigned == ["token"]  # the others were already equal

    def test_the_id_is_never_assigned_on_update(self) -> None:
        token = make_token()
        row = RecordingRow(
            id=uuid4(), user_id=uuid4(), token="x", expires_at=datetime(2000, 1, 1)
        )

        TokenMapper().update_orm_from_agg(as_orm(row), token)

        assert "id" not in row.assigned

    def test_the_version_is_left_alone(self) -> None:
        orm = TokenMapper().agg_to_orm(make_token())

        assert (
            orm.version is None
        )  # filled by the database default, never by the mapper

    def test_writing_validates_the_aggregates_invariants(self) -> None:
        from ..domain_models import InvariantViolation

        class Strict(Token):
            def validate_invariants(self) -> None:
                raise InvariantViolation("no")

        class StrictMapper(FlatAggregateMapper[Strict, TokenORM]):
            pass

        strict = Strict(make_token().to_snapshot())
        with pytest.raises(InvariantViolation):
            StrictMapper().agg_to_orm(strict)
