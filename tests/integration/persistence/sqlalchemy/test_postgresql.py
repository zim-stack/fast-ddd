"""The unit of work against a real PostgreSQL server.

Skipped unless `FAST_DDD_PG_URL` is set, for example:

    FAST_DDD_PG_URL=postgresql+asyncpg://user:pass@localhost/test pytest -k postgresql

These cover what SQLite cannot show: the database's own constraint names, real
serialization failures and deadlocks, and `SKIP LOCKED` between parallel relays.
"""

import asyncio
import os
from collections.abc import AsyncIterator
from typing import Any

import pytest
import pytest_asyncio
from dotenv import load_dotenv
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from fast_ddd.application.ports.exceptions import ConcurrencyError, DuplicateError
from fast_ddd.infrastructure.persistence.outbox import OutboxWriter
from fast_ddd.infrastructure.persistence.sqlalchemy.alchemy_uow import AlchemyUowFactory
from tests.integration.persistence.sqlalchemy.app_models import (
    AppUow,
    OrderPlaced,
    PlacedMapper,
    make_order,
    make_token,
)
from tests.integration.persistence.sqlalchemy.graph_models import (
    Alpha,
    Beta,
    Child,
    GraphBase,
    GraphUow,
    Hard1,
    Hard2,
    Node,
    NodeSnapshot,
    Parent,
)
from tests.unit.infrastructure.persistence.domain_models import Invoice, InvoiceSnapshot
from tests.unit.infrastructure.persistence.sqlalchemy.models import Base, InvoiceORM

load_dotenv(".env")
PG_URL = os.environ.get("FAST_DDD_PG_URL")
pytestmark = pytest.mark.skipif(
    PG_URL is None, reason="set FAST_DDD_PG_URL to run PostgreSQL tests"
)


def make[N: Node](cls: type[N], id_: int, ref: int | None = None) -> N:
    return cls(NodeSnapshot(id=id_, ref=ref, name=""))


@pytest_asyncio.fixture
async def pg_engine() -> AsyncIterator[AsyncEngine]:
    assert PG_URL is not None
    engine = create_async_engine(PG_URL)
    async with engine.begin() as conn:
        for metadata in (GraphBase.metadata, Base.metadata):
            await conn.run_sync(metadata.drop_all)
        for metadata in (Base.metadata, GraphBase.metadata):
            await conn.run_sync(metadata.create_all)
    yield engine
    async with engine.begin() as conn:
        for metadata in (GraphBase.metadata, Base.metadata):
            await conn.run_sync(metadata.drop_all)
    await engine.dispose()


@pytest.fixture
def pg_sessions(pg_engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(pg_engine, expire_on_commit=False)


@pytest.fixture
def app(pg_sessions: async_sessionmaker[AsyncSession]) -> AlchemyUowFactory[AppUow]:
    return AlchemyUowFactory(
        AppUow, pg_sessions, outbox_writer=OutboxWriter(PlacedMapper())
    )


@pytest.fixture
def graph(pg_sessions: async_sessionmaker[AsyncSession]) -> AlchemyUowFactory[GraphUow]:
    return AlchemyUowFactory(GraphUow, pg_sessions)


class TestEndToEnd:
    async def test_commit_and_rollback(
        self,
        app: AlchemyUowFactory[AppUow],
        pg_sessions: async_sessionmaker[AsyncSession],
    ) -> None:
        async with app() as uow:
            uow.orders.add(make_order(1, "ann"))

        with pytest.raises(ValueError):
            async with app() as uow:
                uow.orders.add(make_order(2))
                raise ValueError("abort")

        async with pg_sessions() as session:
            from tests.unit.infrastructure.persistence.sqlalchemy.models import OrderORM

            assert [
                r.id for r in (await session.execute(select(OrderORM.id))).all()
            ] == [1]


class TestErrorMapping:
    async def test_a_unique_violation_names_the_constraint(
        self, app: AlchemyUowFactory[AppUow]
    ) -> None:
        async with app() as uow:
            uow.tokens.add(make_token("taken"))

        with pytest.raises(DuplicateError) as info:
            async with app() as uow:
                uow.tokens.add(make_token("taken"))

        assert info.value.constraint == "uq_tokens_token"  # from the naming convention

    async def test_a_serialization_failure_is_a_retryable_concurrency_error(
        self, pg_engine: AsyncEngine
    ) -> None:
        serializable = async_sessionmaker(
            pg_engine.execution_options(isolation_level="SERIALIZABLE"),
            expire_on_commit=False,
        )
        factory = AlchemyUowFactory(AppUow, serializable)

        with pytest.raises(ConcurrencyError) as info:
            async with factory() as first, factory() as second:
                # Both read the table, then both write to it: a write-skew cycle.
                await first.session.execute(
                    select(func.count()).select_from(InvoiceORM)
                )
                await second.session.execute(
                    select(func.count()).select_from(InvoiceORM)
                )
                first.session.add(InvoiceORM(id=1, number="a"))
                second.session.add(InvoiceORM(id=2, number="b"))
                await first.session.flush()
                await second.session.flush()

        assert info.value.retryable

    async def test_a_deadlock_aborts_one_side_as_a_concurrency_error(
        self,
        app: AlchemyUowFactory[AppUow],
        pg_sessions: async_sessionmaker[AsyncSession],
    ) -> None:
        async with app() as uow:
            uow.invoices.add(Invoice(InvoiceSnapshot(id=1, number="one")))
            uow.invoices.add(Invoice(InvoiceSnapshot(id=2, number="two")))

        holding = [asyncio.Event(), asyncio.Event()]

        async def worker(first: int, second: int, mine: int) -> None:
            async with app() as uow:
                await uow.session.execute(
                    update(InvoiceORM).where(InvoiceORM.id == first).values(number="x")
                )
                holding[mine].set()
                await holding[
                    1 - mine
                ].wait()  # both now hold one row and want the other's
                await uow.session.execute(
                    update(InvoiceORM).where(InvoiceORM.id == second).values(number="y")
                )

        results = await asyncio.gather(
            worker(1, 2, 0), worker(2, 1, 1), return_exceptions=True
        )

        failures = [r for r in results if isinstance(r, BaseException)]
        assert len(failures) == 1 and isinstance(
            failures[0], ConcurrencyError
        )  # the other one finished


class TestFlushOrderOnPostgres:
    async def test_a_child_registered_before_its_parent_commits(
        self, graph: AlchemyUowFactory[GraphUow]
    ) -> None:
        async with graph() as uow:
            uow.children.add(make(Child, 1, ref=1))
            uow.parents.add(make(Parent, 1))

    async def test_a_deferred_cycle_commits(
        self, graph: AlchemyUowFactory[GraphUow]
    ) -> None:
        async with graph() as uow:
            uow.alphas.add(make(Alpha, 1, ref=1))
            uow.betas.add(make(Beta, 1, ref=1))

    async def test_an_immediate_cycle_is_rejected_by_the_database(
        self, graph: AlchemyUowFactory[GraphUow]
    ) -> None:
        with pytest.raises(IntegrityError):
            async with graph() as uow:
                uow.hard1s.add(make(Hard1, 1, ref=1))
                uow.hard2s.add(make(Hard2, 1, ref=1))

    async def test_re_pointing_then_deleting_the_old_parent(
        self, graph: AlchemyUowFactory[GraphUow]
    ) -> None:
        async with graph() as uow:
            uow.parents.add(make(Parent, 1))
            uow.children.add(make(Child, 1, ref=1))

        async with graph() as uow:
            old = await uow.parents.get_by_id(1)
            child = await uow.children.get_by_id(1)
            assert old is not None and child is not None
            uow.parents.add(make(Parent, 2))
            child.point_to(2)
            uow.parents.remove(old)


class TestParallelRelays:
    async def test_two_relays_never_take_the_same_record(
        self, app: AlchemyUowFactory[AppUow]
    ) -> None:
        for i in range(1, 5):
            order = make_order(i)
            order.record_event(OrderPlaced(order_id=i))
            async with app() as uow:
                uow.orders.add(order)

        async with app() as first:
            taken_by_first = await first.outbox.fetch_undispatched(2)  # locks its rows
            async with app() as second:
                taken_by_second = await second.outbox.fetch_undispatched(
                    2
                )  # skips the locked ones

        ids_first = {r.id for r in taken_by_first}
        ids_second = {r.id for r in taken_by_second}
        assert len(ids_first) == 2 and len(ids_second) == 2
        assert ids_first.isdisjoint(ids_second)

    async def test_the_payload_round_trips_as_jsonb(
        self, app: AlchemyUowFactory[AppUow]
    ) -> None:
        order = make_order(1)
        order.record_event(OrderPlaced(order_id=1))
        async with app() as uow:
            uow.orders.add(order)

        async with app() as uow:
            (record,) = await uow.outbox.fetch_undispatched(10)

        assert record.payload == {"order_id": 1, "event_type": "order.placed.v1"}


_ = Any  # (kept for readers extending these tests with ad-hoc statements)
