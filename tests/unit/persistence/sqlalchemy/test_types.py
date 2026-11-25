from dataclasses import dataclass
from uuid import UUID, uuid4

import attrs
import pytest
from sqlalchemy import Integer, String, Uuid, select, type_coerce
from sqlalchemy.dialects import sqlite

from fast_ddd.infrastructure.persistence.sqlalchemy.types import value_object_type

from .conftest import StubUow
from .models import ReceiptId, ReceiptORM


@dataclass(frozen=True)
class Code:
    value: str


@attrs.frozen
class Number:
    n: int


@dataclass(frozen=True)
class Money:
    amount: int
    currency: str


DIALECT = sqlite.dialect()


class TestValueObjectType:
    def test_the_single_field_is_detected(self) -> None:
        type_ = value_object_type(Code, String(10))

        assert type_.process_bind_param(Code("A1"), DIALECT) == "A1"
        assert type_.process_result_value("A1", DIALECT) == Code("A1")

    def test_attrs_value_objects_work_too(self) -> None:
        type_ = value_object_type(Number, Integer())

        assert type_.process_bind_param(Number(7), DIALECT) == 7
        assert type_.process_result_value(7, DIALECT) == Number(7)

    def test_none_passes_through(self) -> None:
        type_ = value_object_type(Code, String(10))

        assert type_.process_bind_param(None, DIALECT) is None
        assert type_.process_result_value(None, DIALECT) is None

    def test_raw_values_are_accepted_in_comparisons(self) -> None:
        type_ = value_object_type(Code, String(10))

        assert type_.process_bind_param("A1", DIALECT) == "A1"

    def test_python_type_is_the_value_object(self) -> None:
        assert value_object_type(Code, String(10)).python_type is Code

    def test_several_fields_need_an_explicit_attribute(self) -> None:
        with pytest.raises(TypeError, match="pass attribute="):
            value_object_type(Money, Integer())

        type_ = value_object_type(Money, Integer(), attribute="amount")
        assert type_.process_bind_param(Money(5, "EUR"), DIALECT) == 5

    def test_other_classes_are_rejected(self) -> None:
        with pytest.raises(TypeError, match="dataclass or an attrs class"):
            value_object_type(int, Integer())

    def test_each_call_builds_its_own_type(self) -> None:
        a, b = value_object_type(Code, String(10)), value_object_type(Number, Integer())

        assert type(a) is not type(b)
        assert type(a).__name__ == "CodeType"


class TestRoundTripThroughTheDatabase:
    async def test_the_value_object_is_stored_as_its_field_and_read_back(
        self, uow: StubUow
    ) -> None:
        rid = ReceiptId(uuid4())
        uow.session.add(ReceiptORM(id=rid, amount=5))
        await uow.session.commit()

        row = (await uow.session.execute(select(ReceiptORM))).scalar_one()

        assert row.id == rid and isinstance(row.id, ReceiptId)

    async def test_the_database_holds_the_raw_uuid(self, uow: StubUow) -> None:
        rid = ReceiptId(uuid4())
        uow.session.add(ReceiptORM(id=rid, amount=5))
        await uow.session.commit()

        # type_coerce bypasses the TypeDecorator to show what the database holds
        raw = (
            await uow.session.execute(
                select(type_coerce(ReceiptORM.__table__.c.id, Uuid()))
            )
        ).scalar_one()

        assert isinstance(raw, UUID) and raw == rid.value

    async def test_get_and_where_accept_the_value_object_and_the_raw_value(
        self, uow: StubUow
    ) -> None:
        rid = ReceiptId(uuid4())
        uow.session.add(ReceiptORM(id=rid, amount=5))
        await uow.session.commit()

        assert await uow.session.get(ReceiptORM, rid) is not None
        by_vo = await uow.session.execute(
            select(ReceiptORM).where(ReceiptORM.id == rid)
        )
        by_raw = await uow.session.execute(
            select(ReceiptORM).where(ReceiptORM.id == rid.value)
        )
        assert by_vo.scalar_one().amount == by_raw.scalar_one().amount == 5
