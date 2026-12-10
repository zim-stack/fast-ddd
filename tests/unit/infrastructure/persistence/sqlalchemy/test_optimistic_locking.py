"""Optimistic locking must cover the WHOLE aggregate, not only the root row.

SQLAlchemy bumps `version` only when it UPDATEs the root row. A change that
touches child rows alone leaves the root row alone, so without help two
concurrent edits of different children would both succeed. The repository's
mapper adapter bumps the version explicitly whenever an aggregate changed.
"""

from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import selectinload
from sqlalchemy.orm.exc import StaleDataError

from fast_ddd.infrastructure.persistence.sqlalchemy.alchemy_repository import (
    AlchemyRepository,
)

from ..domain_models import (
    Candidate,
    CandidateSnapshot,
    LineSnapshot,
    Order,
    OrderSnapshot,
)
from .conftest import StubUow, flush, save
from .models import (
    OrderMapper,
    OrderORM,
    OrderRepository,
    UserORM,
    UserRepository,
)


def make_order(id_: int = 1, customer: str = "ann", *skus: str) -> Order:
    lines = tuple(LineSnapshot(id=i, sku=s, quantity=1) for i, s in enumerate(skus, 1))
    return Order(OrderSnapshot(id=id_, customer=customer, lines=lines))


async def version_of(open_uow, orm_cls, id_) -> int:
    async with open_uow() as other:
        stmt = select(orm_cls.version).where(orm_cls.id == id_)
        return (await other.session.execute(stmt)).scalar_one()


class UnversionedOrders(AlchemyRepository[Order, OrderORM, int]):
    mapper_cls = OrderMapper
    load_options = (selectinload(OrderORM.lines),)
    versioned = False


async def seeded(uow: StubUow, repo_cls=OrderRepository) -> None:
    repo_cls(uow).add(make_order(1, "ann", "a", "b"))
    await save(uow)


class TestWhatSqlAlchemyDoesOnItsOwn:
    async def test_a_child_only_change_does_not_bump_the_root_version(
        self, uow: StubUow, open_uow
    ) -> None:
        # The reason the mapper adapter exists. Mapper used directly, no adapter.
        await seeded(uow)
        orm = (
            await uow.session.execute(
                select(OrderORM)
                .options(selectinload(OrderORM.lines))
                .where(OrderORM.id == 1)
            )
        ).scalar_one()

        orm.lines[0].quantity = 99  # child row only
        await uow.session.flush()
        await uow.session.commit()

        assert await version_of(open_uow, OrderORM, 1) == 1  # unchanged!


class TestWholeAggregateVersioning:
    async def test_a_child_only_change_bumps_the_version_once(
        self, uow: StubUow, open_uow
    ) -> None:
        await seeded(uow)
        order = await OrderRepository(uow).get_by_id(1)
        assert order is not None
        order.lines[0].change_quantity(99)
        await save(uow)

        assert await version_of(open_uow, OrderORM, 1) == 2

    async def test_a_root_only_change_bumps_the_version_once(
        self, uow: StubUow, open_uow
    ) -> None:
        await seeded(uow)
        order = await OrderRepository(uow).get_by_id(1)
        assert order is not None
        order.rename("bob")
        await save(uow)

        assert await version_of(open_uow, OrderORM, 1) == 2

    async def test_a_root_and_child_change_still_bumps_exactly_once(
        self, uow: StubUow, open_uow
    ) -> None:
        await seeded(uow)
        order = await OrderRepository(uow).get_by_id(1)
        assert order is not None
        order.rename("bob")
        order.lines[0].change_quantity(99)
        order.add_line("c")
        await save(uow)

        assert await version_of(open_uow, OrderORM, 1) == 2  # not 3: no double bump

    async def test_adding_and_removing_children_bumps_the_version(
        self, uow: StubUow, open_uow
    ) -> None:
        await seeded(uow)
        order = await OrderRepository(uow).get_by_id(1)
        assert order is not None
        order.remove_line(2)
        await save(uow)

        assert await version_of(open_uow, OrderORM, 1) == 2

    async def test_an_unchanged_aggregate_keeps_its_version(
        self, uow: StubUow, open_uow
    ) -> None:
        await seeded(uow)
        await OrderRepository(uow).get_by_id(1)

        await save(uow)

        assert await version_of(open_uow, OrderORM, 1) == 1

    async def test_each_committed_change_adds_one(self, uow: StubUow, open_uow) -> None:
        await seeded(uow)
        for quantity in (5, 6, 7):
            order = await OrderRepository(uow).get_by_id(1)
            assert order is not None
            order.lines[0].change_quantity(quantity)
            await save(uow)

        assert await version_of(open_uow, OrderORM, 1) == 4

    async def test_a_new_aggregate_starts_at_version_one(
        self, uow: StubUow, open_uow
    ) -> None:
        await seeded(uow)

        assert await version_of(open_uow, OrderORM, 1) == 1


class TestConflictDetection:
    async def test_a_concurrent_child_edit_is_detected(
        self, uow: StubUow, open_uow
    ) -> None:
        await seeded(uow)
        mine = await OrderRepository(uow).get_by_id(1)
        assert mine is not None
        async with open_uow() as other:
            theirs = await OrderRepository(other).get_by_id(1)
            assert theirs is not None
            theirs.lines[0].change_quantity(9)  # a DIFFERENT child than mine
            await save(other)

        mine.lines[1].change_quantity(7)

        with pytest.raises(StaleDataError):
            await flush(uow)

    async def test_a_concurrent_root_edit_is_detected(
        self, uow: StubUow, open_uow
    ) -> None:
        await seeded(uow)
        mine = await OrderRepository(uow).get_by_id(1)
        assert mine is not None
        async with open_uow() as other:
            theirs = await OrderRepository(other).get_by_id(1)
            assert theirs is not None
            theirs.rename("bob")
            await save(other)

        mine.rename("carl")

        with pytest.raises(StaleDataError):
            await flush(uow)

    async def test_a_child_edit_after_a_root_edit_is_detected(
        self, uow: StubUow, open_uow
    ) -> None:
        await seeded(uow)
        mine = await OrderRepository(uow).get_by_id(1)
        assert mine is not None
        async with open_uow() as other:
            theirs = await OrderRepository(other).get_by_id(1)
            assert theirs is not None
            theirs.rename("bob")
            await save(other)

        mine.lines[0].change_quantity(9)

        with pytest.raises(StaleDataError):
            await flush(uow)

    async def test_sequential_edits_do_not_conflict(
        self, uow: StubUow, open_uow
    ) -> None:
        await seeded(uow)
        async with open_uow() as other:
            theirs = await OrderRepository(other).get_by_id(1)
            assert theirs is not None
            theirs.lines[0].change_quantity(9)
            await save(other)

        mine = await OrderRepository(uow).get_by_id(1)  # read AFTER their commit
        assert mine is not None
        mine.lines[1].change_quantity(7)
        await save(uow)

        assert await version_of(open_uow, OrderORM, 1) == 3


class TestPolymorphicVersioning:
    async def test_a_change_in_the_subclass_table_alone_bumps_the_base_version(
        self, uow: StubUow, open_uow
    ) -> None:
        cid = uuid4()
        UserRepository(uow).add(
            Candidate(CandidateSnapshot(id=cid, name="ann", resume_url="cv"))
        )
        await save(uow)
        candidate = await UserRepository(uow).get_by_id(cid)
        assert candidate is not None
        candidate._state.resume_url = "cv2"  # only candidates.resume_url changes
        await save(uow)

        assert await version_of(open_uow, UserORM, cid) == 2

    async def test_a_subclass_only_edit_conflicts_with_a_concurrent_base_edit(
        self, uow: StubUow, open_uow
    ) -> None:
        cid = uuid4()
        UserRepository(uow).add(
            Candidate(CandidateSnapshot(id=cid, name="ann", resume_url="cv"))
        )
        await save(uow)
        mine = await UserRepository(uow).get_by_id(cid)
        assert mine is not None
        async with open_uow() as other:
            theirs = await UserRepository(other).get_by_id(cid)
            assert theirs is not None
            theirs.rename("anna")
            await save(other)

        mine._state.resume_url = "cv2"

        with pytest.raises(StaleDataError):
            await flush(uow)


class TestOptingOut:
    async def test_without_the_guarantee_a_child_only_change_leaves_the_version_alone(
        self, uow: StubUow, open_uow
    ) -> None:
        await seeded(uow, UnversionedOrders)
        order = await UnversionedOrders(uow).get_by_id(1)
        assert order is not None
        order.lines[0].change_quantity(99)
        await save(uow)

        assert await version_of(open_uow, OrderORM, 1) == 1

    async def test_root_changes_are_still_versioned_by_sqlalchemy_itself(
        self, uow: StubUow, open_uow
    ) -> None:
        # The opt-out only drops the whole-aggregate guarantee. To remove
        # optimistic locking entirely, leave VersionedMixin off the model.
        await seeded(uow, UnversionedOrders)
        order = await UnversionedOrders(uow).get_by_id(1)
        assert order is not None
        order.rename("bob")
        await save(uow)

        assert await version_of(open_uow, OrderORM, 1) == 2
