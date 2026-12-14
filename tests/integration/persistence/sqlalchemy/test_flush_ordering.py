"""Dependency-ordered, phased flushing against a real database with enforced foreign keys.

Every aggregate here references another ONLY by a foreign-key column (no
`relationship()`), the case SQLAlchemy does not order by itself.
"""

import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

import pytest
from sqlalchemy import event, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from sqlalchemy.orm import Session

from fast_ddd.application.ports.exceptions import DuplicateError
from fast_ddd.infrastructure.persistence.sqlalchemy.alchemy_uow import AlchemyUowFactory
from tests.integration.persistence.sqlalchemy.app_models import AppUow, make_token
from tests.integration.persistence.sqlalchemy.graph_models import (
    Alpha,
    AlphaORM,
    Beta,
    BetaORM,
    Cat,
    CatORM,
    Child,
    ChildORM,
    GraphUow,
    Hard1,
    Hard1ORM,
    Hard2,
    Hard2ORM,
    Left,
    LeftORM,
    Node,
    NodeSnapshot,
    Parent,
    ParentORM,
    Right,
    RightORM,
)

type Read = Callable[[Any], Any]


def make[N: Node](cls: type[N], id_: int, ref: int | None = None, name: str = "") -> N:
    return cls(NodeSnapshot(id=id_, ref=ref, name=name))


async def stored(read: Read, orm_cls: Any) -> dict[int, int | None]:
    """id -> ref of every row in a table."""
    rows = await read(select(orm_cls.id, orm_cls.ref))
    return {row.id: row.ref for row in rows}


@contextmanager
def count_flushes() -> Iterator[list[int]]:
    """Count the flushes that wrote something, across every session of the factory."""
    flushes: list[int] = []

    def on_flush(_session: object, _context: object) -> None:
        flushes.append(1)

    event.listen(
        Session, "after_flush", on_flush
    )  # every session: the unit of work owns its own
    try:
        yield flushes
    finally:
        event.remove(Session, "after_flush", on_flush)


class TestParentsBeforeChildren:
    async def test_a_child_registered_before_its_parent_still_commits(
        self, graph_uow: AlchemyUowFactory[GraphUow], read: Read
    ) -> None:
        async with graph_uow() as uow:
            uow.children.add(make(Child, 1, ref=1))  # registered FIRST
            uow.parents.add(make(Parent, 1))

        assert await stored(read, ChildORM) == {1: 1}
        assert await stored(read, ParentORM) == {1: None}

    async def test_the_same_with_the_parent_registered_first(
        self, graph_uow: AlchemyUowFactory[GraphUow], read: Read
    ) -> None:
        async with graph_uow() as uow:
            uow.parents.add(make(Parent, 1))
            uow.children.add(make(Child, 1, ref=1))

        assert await stored(read, ChildORM) == {1: 1}

    async def test_many_aggregates_interleaved(
        self, graph_uow: AlchemyUowFactory[GraphUow], read: Read
    ) -> None:
        async with graph_uow() as uow:
            for i in range(1, 6):
                uow.children.add(make(Child, i, ref=i))
                uow.parents.add(make(Parent, i))

        assert await stored(read, ChildORM) == {i: i for i in range(1, 6)}

    async def test_one_flush_per_table_group(
        self,
        graph_uow: AlchemyUowFactory[GraphUow],
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        with count_flushes() as flushes:
            async with graph_uow() as uow:
                for i in range(1, 4):
                    uow.children.add(make(Child, i, ref=i))
                    uow.parents.add(make(Parent, i))

        assert len(flushes) == 2  # parents, then children: not one per aggregate

    async def test_aggregates_of_one_table_share_a_flush(
        self,
        graph_uow: AlchemyUowFactory[GraphUow],
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        with count_flushes() as flushes:
            async with graph_uow() as uow:
                for i in range(1, 4):
                    uow.parents.add(make(Parent, i))

        assert len(flushes) == 1


class TestUpdatesAfterInserts:
    async def test_a_child_can_be_pointed_at_a_parent_created_in_the_same_transaction(
        self, graph_uow: AlchemyUowFactory[GraphUow], read: Read
    ) -> None:
        async with graph_uow() as uow:
            uow.parents.add(make(Parent, 1))
            uow.children.add(make(Child, 1, ref=1))

        async with graph_uow() as uow:
            child = await uow.children.get_by_id(1)
            assert child is not None
            uow.parents.add(make(Parent, 2))  # a new parent ...
            child.point_to(2)  # ... the child moves to it

        assert await stored(read, ChildORM) == {1: 2}

    async def test_re_pointing_a_child_then_deleting_its_old_parent(
        self, graph_uow: AlchemyUowFactory[GraphUow], read: Read
    ) -> None:
        # Needs insert -> update -> delete. Deleting first would break the foreign key.
        async with graph_uow() as uow:
            uow.parents.add(make(Parent, 1))
            uow.children.add(make(Child, 1, ref=1))

        async with graph_uow() as uow:
            old_parent = await uow.parents.get_by_id(1)
            child = await uow.children.get_by_id(1)
            assert old_parent is not None and child is not None
            uow.parents.add(make(Parent, 2))
            child.point_to(2)
            uow.parents.remove(old_parent)

        assert await stored(read, ParentORM) == {2: None}
        assert await stored(read, ChildORM) == {1: 2}


class TestDeletesChildrenFirst:
    async def test_a_parent_and_its_children_can_be_removed_together(
        self, graph_uow: AlchemyUowFactory[GraphUow], read: Read
    ) -> None:
        async with graph_uow() as uow:
            uow.parents.add(make(Parent, 1))
            uow.children.add(make(Child, 1, ref=1))

        async with graph_uow() as uow:
            parent = await uow.parents.get_by_id(1)
            child = await uow.children.get_by_id(1)
            assert parent is not None and child is not None
            uow.parents.remove(parent)  # registered first, deleted last
            uow.children.remove(child)

        assert (
            await stored(read, ParentORM) == {} and await stored(read, ChildORM) == {}
        )

    async def test_removing_a_parent_that_still_has_a_child_is_rejected(
        self, graph_uow: AlchemyUowFactory[GraphUow], read: Read
    ) -> None:
        async with graph_uow() as uow:
            uow.parents.add(make(Parent, 1))
            uow.children.add(make(Child, 1, ref=1))

        with pytest.raises(
            IntegrityError
        ):  # a real foreign-key violation: not translated
            async with graph_uow() as uow:
                parent = await uow.parents.get_by_id(1)
                assert parent is not None
                uow.parents.remove(parent)

        assert await stored(read, ParentORM) == {1: None}  # rolled back


class TestForeignKeyCycles:
    async def test_a_cycle_with_deferred_constraints_is_flushed_together(
        self,
        graph_uow: AlchemyUowFactory[GraphUow],
        session_factory: async_sessionmaker[AsyncSession],
        read: Read,
    ) -> None:
        with count_flushes() as flushes:
            async with graph_uow() as uow:
                uow.alphas.add(make(Alpha, 1, ref=1))
                uow.betas.add(make(Beta, 1, ref=1))

        assert await stored(read, AlphaORM) == {1: 1} and await stored(
            read, BetaORM
        ) == {1: 1}
        assert len(flushes) == 1  # one group: delegated to the schema's deferred checks

    async def test_a_cycle_with_immediate_constraints_cannot_be_flushed(
        self, graph_uow: AlchemyUowFactory[GraphUow], read: Read
    ) -> None:
        with pytest.raises(IntegrityError):
            async with graph_uow() as uow:
                uow.hard1s.add(make(Hard1, 1, ref=1))
                uow.hard2s.add(make(Hard2, 1, ref=1))

        assert await stored(read, Hard1ORM) == {} and await stored(read, Hard2ORM) == {}


@contextmanager
def record_insert_order(engine: AsyncEngine) -> Iterator[list[str]]:
    """The table of every INSERT the database receives, in order."""
    tables: list[str] = []

    def on_execute(
        _conn: object, _cursor: object, statement: str, *_rest: object
    ) -> None:
        match = re.match(r"\s*INSERT INTO (\w+)", statement)
        if match:
            tables.append(match.group(1))

    event.listen(engine.sync_engine, "before_cursor_execute", on_execute)
    try:
        yield tables
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", on_execute)


class LeftFirstUow(GraphUow):
    flush_order = (LeftORM, RightORM)


class RightFirstUow(GraphUow):
    flush_order = (RightORM, LeftORM)


class TestExplicitOrder:
    """`lefts` and `rights` have no foreign key, so only `flush_order` can order them."""

    @pytest.mark.parametrize(
        ("uow_cls", "expected"),
        [(LeftFirstUow, ["lefts", "rights"]), (RightFirstUow, ["rights", "lefts"])],
    )
    async def test_the_listed_order_decides(
        self,
        uow_cls: type[GraphUow],
        expected: list[str],
        session_factory: async_sessionmaker[AsyncSession],
        engine: AsyncEngine,
    ) -> None:
        with record_insert_order(engine) as inserts:
            async with AlchemyUowFactory(uow_cls, session_factory)() as uow:
                uow.rights.add(make(Right, 1))  # registered in the opposite order
                uow.lefts.add(make(Left, 1))

        assert inserts == expected


class TestDocumentedLimitations:
    """Behavior that is deliberate and documented in the `flush_order` module."""

    async def test_a_self_referencing_table_can_be_inserted(
        self, graph_uow: AlchemyUowFactory[GraphUow], read: Read
    ) -> None:
        async with graph_uow() as uow:
            uow.cats.add(make(Cat, 1))
            uow.cats.add(make(Cat, 2, ref=1))

        assert await stored(read, CatORM) == {1: None, 2: 1}

    @pytest.mark.parametrize(
        ("parent_id", "child_id", "succeeds"),
        [(2, 1, True), (1, 2, False)],  # deletes go out in primary-key order
    )
    async def test_deleting_a_self_referencing_pair_depends_on_primary_key_order(
        self,
        parent_id: int,
        child_id: int,
        succeeds: bool,
        graph_uow: AlchemyUowFactory[GraphUow],
        read: Read,
    ) -> None:
        async with graph_uow() as uow:
            uow.cats.add(make(Cat, parent_id))
            uow.cats.add(make(Cat, child_id, ref=parent_id))

        async def remove_both() -> None:
            async with graph_uow() as uow:
                parent = await uow.cats.get_by_id(parent_id)
                child = await uow.cats.get_by_id(child_id)
                assert parent is not None and child is not None
                uow.cats.remove(child)
                uow.cats.remove(parent)

        if succeeds:
            await remove_both()
            assert await stored(read, CatORM) == {}
        else:
            with pytest.raises(
                IntegrityError
            ):  # the parent is deleted first, by key order
                await remove_both()
            assert len(await stored(read, CatORM)) == 2  # rolled back

    async def test_replacing_a_unique_value_in_one_transaction_is_not_supported(
        self, app_uow: AlchemyUowFactory[AppUow]
    ) -> None:
        # "Deletes first" is not implemented: inserts run before deletes, so the
        # new row meets the old one's unique value.
        async with app_uow() as uow:
            uow.tokens.add(make_token("same"))

        with pytest.raises(DuplicateError):
            async with app_uow() as uow:
                old = await uow.tokens.get_by_token("same")
                assert old is not None
                uow.tokens.remove(old)
                uow.tokens.add(make_token("same"))
