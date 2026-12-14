"""Database errors become application errors, from anywhere in the block."""

from collections.abc import Callable
from datetime import datetime
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import insert, select
from sqlalchemy.exc import IntegrityError

from fast_ddd.application.ports.exceptions import (
    ConcurrencyError,
    DuplicateError,
    TransientError,
)
from fast_ddd.infrastructure.persistence.sqlalchemy.alchemy_uow import AlchemyUowFactory
from tests.integration.persistence.sqlalchemy.app_models import (
    AppUow,
    make_order,
    make_token,
)
from tests.unit.infrastructure.persistence.sqlalchemy.models import OrderORM, TokenORM

type Read = Callable[[Any], Any]


class TestDuplicates:
    async def test_a_unique_violation_at_flush_is_a_duplicate_error(
        self, app_uow: AlchemyUowFactory[AppUow], read: Read
    ) -> None:
        async with app_uow() as uow:
            uow.tokens.add(make_token("taken"))

        with pytest.raises(DuplicateError) as info:
            async with app_uow() as uow:
                uow.tokens.add(make_token("taken"))

        assert isinstance(info.value.__cause__, IntegrityError)  # the original is kept
        assert len(await read(select(TokenORM.id))) == 1  # the second write rolled back

    async def test_on_sqlite_the_constraint_is_named_after_its_columns(
        self, app_uow: AlchemyUowFactory[AppUow]
    ) -> None:
        async with app_uow() as uow:
            uow.tokens.add(make_token("taken"))

        with pytest.raises(DuplicateError) as info:
            async with app_uow() as uow:
                uow.tokens.add(make_token("taken"))

        assert info.value.constraint == "tokens.token"

    async def test_a_duplicate_primary_key_is_a_duplicate_too(
        self, app_uow: AlchemyUowFactory[AppUow]
    ) -> None:
        async with app_uow() as uow:
            uow.orders.add(make_order(1))

        with pytest.raises(DuplicateError):
            async with app_uow() as uow:
                uow.orders.add(make_order(1))

    async def test_a_duplicate_is_not_retryable(
        self, app_uow: AlchemyUowFactory[AppUow]
    ) -> None:
        async with app_uow() as uow:
            uow.tokens.add(make_token("taken"))

        with pytest.raises(DuplicateError) as info:
            async with app_uow() as uow:
                uow.tokens.add(make_token("taken"))

        assert not isinstance(info.value, TransientError)


class TestConcurrency:
    async def test_two_writers_of_one_aggregate_conflict(
        self, app_uow: AlchemyUowFactory[AppUow], read: Read
    ) -> None:
        async with app_uow() as uow:
            uow.orders.add(make_order(1, "ann"))

        with pytest.raises(ConcurrencyError) as info:
            async with app_uow() as slow:
                slow_order = await slow.orders.get_by_id(1)
                assert slow_order is not None
                async with app_uow() as fast:  # loads the same version, commits first
                    fast_order = await fast.orders.get_by_id(1)
                    assert fast_order is not None
                    fast_order.rename("fast")
                slow_order.rename("slow")  # now based on a stale read

        assert info.value.retryable and isinstance(info.value, TransientError)
        rows = await read(select(OrderORM.customer))
        assert [r.customer for r in rows] == ["fast"]  # the loser's write did not land

    async def test_a_change_to_only_a_child_still_conflicts(
        self, app_uow: AlchemyUowFactory[AppUow]
    ) -> None:
        # The version covers the WHOLE aggregate, not just the root row.
        async with app_uow() as uow:
            uow.orders.add(make_order(1))

        with pytest.raises(ConcurrencyError):
            async with app_uow() as slow:
                slow_order = await slow.orders.get_by_id(1)
                assert slow_order is not None
                async with app_uow() as fast:
                    fast_order = await fast.orders.get_by_id(1)
                    assert fast_order is not None
                    fast_order.add_line("sku-a")
                slow_order.add_line("sku-b")

    async def test_running_the_use_case_again_succeeds(
        self, app_uow: AlchemyUowFactory[AppUow], read: Read
    ) -> None:
        async with app_uow() as uow:
            uow.orders.add(make_order(1, "ann"))

        async def rename(to: str, *, interfere: bool) -> None:
            async with app_uow() as uow:
                order = await uow.orders.get_by_id(1)
                assert order is not None
                if interfere:
                    async with app_uow() as other:
                        theirs = await other.orders.get_by_id(1)
                        assert theirs is not None
                        theirs.rename("other")
                order.rename(to)

        with pytest.raises(ConcurrencyError):
            await rename("mine", interfere=True)
        await rename("mine", interfere=False)  # the retry loads fresh data

        assert [r.customer for r in await read(select(OrderORM.customer))] == ["mine"]


class TestErrorsInsideTheBlock:
    async def test_a_database_error_raised_by_a_statement_in_the_block_is_translated(
        self, app_uow: AlchemyUowFactory[AppUow]
    ) -> None:
        def raw_token(token: str) -> Any:
            return insert(TokenORM).values(
                id=uuid4(),
                user_id=uuid4(),
                token=token,
                expires_at=datetime(2031, 1, 1),
            )

        async with app_uow() as uow:
            await uow.session.execute(raw_token("dup"))

        with pytest.raises(DuplicateError) as info:
            async with app_uow() as uow:
                await uow.session.execute(raw_token("dup"))  # fails INSIDE the block

        assert isinstance(info.value.__cause__, IntegrityError)

    async def test_an_error_that_is_not_a_database_error_passes_through_unchanged(
        self, app_uow: AlchemyUowFactory[AppUow]
    ) -> None:
        problem = ValueError("business rule")

        with pytest.raises(ValueError) as info:
            async with app_uow():
                raise problem

        assert info.value is problem

    async def test_a_foreign_key_violation_is_not_mistaken_for_a_duplicate(
        self, app_uow: AlchemyUowFactory[AppUow]
    ) -> None:
        from tests.unit.infrastructure.persistence.sqlalchemy.models import LineORM

        with pytest.raises(IntegrityError) as info:  # order 99 does not exist
            async with app_uow() as uow:
                await uow.session.execute(
                    insert(LineORM).values(order_id=99, id=1, sku="x", quantity=1)
                )

        assert not isinstance(info.value, DuplicateError)
