"""PostgreSQL-only behavior, tested against a real server.

Skipped unless `FAST_DDD_PG_URL` is set, for example:

    FAST_DDD_PG_URL=postgresql+psycopg://user:pass@localhost/test pytest -k postgresql

Each test starts from empty tables (the schema is dropped and recreated), so use
a throwaway database.
"""

import asyncio
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import uuid4

import psycopg
import pytest
import pytest_asyncio
from dotenv import load_dotenv
from sqlalchemy import Sequence, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import joinedload
from sqlalchemy.orm.exc import StaleDataError

from fast_ddd.infrastructure.persistence.exceptions import (
    LockNotAvailableError,
    StaleAggregateError,
)
from fast_ddd.infrastructure.persistence.sqlalchemy.alchemy_repository import (
    AlchemyRepository,
)

from ..domain_models import (
    Candidate,
    CandidateSnapshot,
    LineSnapshot,
    Order,
    OrderSnapshot,
    Token,
    TokenSnapshot,
)
from .conftest import StubUow, flush, save
from .models import (
    Base,
    OrderMapper,
    OrderORM,
    OrderRepository,
    Receipt,
    ReceiptId,
    ReceiptRepository,
    ReceiptSnapshot,
    TokenORM,
    TokenRepository,
    UserRepository,
)

load_dotenv(".env")
PG_URL = os.environ.get("FAST_DDD_PG_URL")
pytestmark = pytest.mark.skipif(
    PG_URL is None, reason="set FAST_DDD_PG_URL to run PostgreSQL tests"
)

ORDER_IDS = Sequence("order_ids", metadata=Base.metadata)


class SequencedOrders(OrderRepository):
    id_sequence = ORDER_IDS


class JoinedOrders(AlchemyRepository[Order, OrderORM, int]):
    mapper_cls = OrderMapper
    load_options = (joinedload(OrderORM.lines),)


@pytest_asyncio.fixture
async def pg_engine() -> AsyncIterator[AsyncEngine]:
    assert PG_URL, "FAST_DDD_PG_URL environment variable not set"
    engine = create_async_engine(PG_URL)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    yield engine
    await engine.dispose()


@pytest_asyncio.fixture
async def pg(pg_engine: AsyncEngine):
    factory = async_sessionmaker(pg_engine, expire_on_commit=False)

    @asynccontextmanager
    async def open_uow() -> AsyncIterator[StubUow]:
        async with factory() as session:
            yield StubUow(session)

    return open_uow


def make_order(id_: int = 1, customer: str = "ann", *skus: str) -> Order:
    lines = tuple(LineSnapshot(id=i, sku=s, quantity=1) for i, s in enumerate(skus, 1))
    return Order(OrderSnapshot(id=id_, customer=customer, lines=lines))


async def seed_order(pg) -> None:
    async with pg() as uow:
        OrderRepository(uow).add(make_order(1, "ann", "a", "b"))
        await save(uow)


class TestRowLocks:
    async def test_the_database_reports_row_lock_support(self, pg) -> None:
        async with pg() as uow:
            repo = OrderRepository(uow)
            await seed_order(pg)

            assert (await repo.get_by_id_for_update(1)) is not None

    async def test_nowait_fails_while_another_transaction_holds_the_lock(
        self, pg
    ) -> None:
        await seed_order(pg)
        async with pg() as holder, pg() as contender:
            await OrderRepository(holder).get_by_id_for_update(1)  # takes the lock

            with pytest.raises(LockNotAvailableError) as info:
                await OrderRepository(contender).get_by_id_for_update(1, nowait=True)

        cause = info.value.__cause__
        assert isinstance(cause, DBAPIError)
        orig = cause.orig

        assert isinstance(orig, psycopg.errors.LockNotAvailable)
        assert orig.sqlstate == "55P03"

    async def test_a_waiting_writer_gets_fresh_data_once_the_lock_is_released(
        self, pg
    ) -> None:
        await seed_order(pg)
        async with pg() as first, pg() as second:
            order = await OrderRepository(first).get_by_id_for_update(1)
            assert order is not None
            waiting = asyncio.create_task(
                OrderRepository(second).get_by_id_for_update(1)
            )
            await asyncio.sleep(0.3)
            assert not waiting.done()  # blocked behind the first transaction

            order.rename("bob")
            await save(first)  # commit releases the lock
            locked = await asyncio.wait_for(waiting, timeout=5)
            assert locked is not None
            assert locked.to_snapshot().customer == "bob"  # sees the committed change
            locked.lines[0].change_quantity(5)
            await save(second)  # no stale write: it re-read under the lock

    async def test_pessimistic_locking_avoids_the_optimistic_conflict(self, pg) -> None:
        await seed_order(pg)
        async with pg() as mine, pg() as theirs:
            my_order = await OrderRepository(mine).get_by_id(1)  # read without locking
            assert my_order is not None
            their_order = await OrderRepository(theirs).get_by_id_for_update(1)
            assert their_order is not None
            their_order.rename("bob")
            await save(theirs)

            my_order.rename("carl")
            with pytest.raises(StaleDataError):  # the unlocked reader loses
                await flush(mine)

    async def test_an_already_tracked_aggregate_is_refreshed_in_place(self, pg) -> None:
        await seed_order(pg)
        async with pg() as mine, pg() as theirs:
            repo = OrderRepository(mine)
            tracked = await repo.get_by_id(1)
            assert tracked is not None
            their_order = await OrderRepository(theirs).get_by_id(1)
            assert their_order is not None
            their_order.add_line("c")
            await save(theirs)

            locked = await repo.get_by_id_for_update(1)

            assert locked is tracked
            assert [l._state.sku for l in tracked.lines] == ["a", "b", "c"]

    async def test_a_tracked_aggregate_with_changes_is_refused(self, pg) -> None:
        await seed_order(pg)
        async with pg() as uow:
            repo = OrderRepository(uow)
            order = await repo.get_by_id(1)
            assert order is not None
            order.rename("bob")

            with pytest.raises(StaleAggregateError):
                await repo.get_by_id_for_update(1)

    async def test_only_the_root_row_is_locked_with_joined_eager_loading(
        self, pg
    ) -> None:
        # FOR UPDATE with an outer join is rejected by PostgreSQL unless it is
        # restricted to the root table, which `of=orm_cls` does.
        await seed_order(pg)
        async with pg() as uow:
            order = await JoinedOrders(uow).get_by_id_for_update(1)
            assert order is not None
            assert [l._state.sku for l in order.lines] == ["a", "b"]

    async def test_polymorphic_aggregates_can_be_locked(self, pg) -> None:
        cid = uuid4()
        async with pg() as uow:
            UserRepository(uow).add(
                Candidate(CandidateSnapshot(id=cid, name="ann", resume_url="cv"))
            )
            await save(uow)
        async with pg() as uow:
            candidate = await UserRepository(uow).get_by_id_for_update(cid, nowait=True)

            assert (
                type(candidate) is Candidate
                and candidate.to_snapshot().resume_url == "cv"
            )


class TestPostgresTypes:
    async def test_uuids_are_stored_in_a_native_uuid_column(self, pg) -> None:
        async with pg() as uow:
            token = Token(
                TokenSnapshot(
                    id=uuid4(),
                    user_id=uuid4(),
                    token="t",
                    expires_at=__import__("datetime").datetime(2030, 1, 1),
                )
            )
            TokenRepository(uow).add(token)
            await save(uow)

            kind = (
                await uow.session.execute(
                    text(
                        "select data_type from information_schema.columns "
                        "where table_name='tokens' and column_name='id'"
                    )
                )
            ).scalar_one()

            assert kind == "uuid"

    async def test_value_object_ids_round_trip(self, pg) -> None:
        rid = ReceiptId(uuid4())
        async with pg() as uow:
            ReceiptRepository(uow).add(Receipt(ReceiptSnapshot(id=rid, amount=5)))
            await save(uow)
        async with pg() as uow:
            receipt = await ReceiptRepository(uow).get_by_id(rid)
            assert receipt is not None
            receipt.change_amount(9)
            await save(uow)
        async with pg() as uow:
            receipt = await ReceiptRepository(uow).get_by_id(rid)
            assert receipt is not None
            assert receipt.to_snapshot().amount == 9


class TestWholeAggregateVersioning:
    async def test_a_child_only_change_bumps_the_version_once(self, pg) -> None:
        await seed_order(pg)
        async with pg() as uow:
            order = await OrderRepository(uow).get_by_id(1)
            assert order is not None
            order.lines[0].change_quantity(99)
            await save(uow)
        async with pg() as uow:
            version = (await uow.session.execute(select(OrderORM.version))).scalar_one()

        assert version == 2

    async def test_concurrent_edits_of_different_children_conflict(self, pg) -> None:
        await seed_order(pg)
        async with pg() as mine, pg() as theirs:
            my_order = await OrderRepository(mine).get_by_id(1)
            assert my_order is not None
            their_order = await OrderRepository(theirs).get_by_id(1)
            assert their_order is not None
            their_order.lines[0].change_quantity(9)
            await save(theirs)

            my_order.lines[1].change_quantity(7)
            with pytest.raises(StaleDataError):
                await flush(mine)


class TestBulkStatements:
    async def test_conflict_safe_insert(self, pg) -> None:
        from datetime import datetime

        def token(value: str) -> Token:
            return Token(
                TokenSnapshot(
                    id=uuid4(),
                    user_id=uuid4(),
                    token=value,
                    expires_at=datetime(2030, 1, 1),
                )
            )

        async with pg() as uow:
            TokenRepository(uow).add(token("dup"))
            await save(uow)
        async with pg() as uow:
            fresh = token("fresh")
            inserted = await TokenRepository(uow).insert_new([fresh, token("dup")])
            await uow.session.commit()

            assert inserted == [fresh.id]
            assert sorted(
                (await uow.session.execute(select(TokenORM.token))).scalars().all()
            ) == ["dup", "fresh"]

    async def test_bulk_delete_returns_ids_and_evicts(self, pg) -> None:
        from datetime import datetime

        user_id = uuid4()
        doomed = Token(
            TokenSnapshot(
                id=uuid4(), user_id=user_id, token="x", expires_at=datetime(2030, 1, 1)
            )
        )
        async with pg() as uow:
            TokenRepository(uow).add(doomed)
            await save(uow)
        async with pg() as uow:
            repo = TokenRepository(uow)
            tracked = await repo.get_by_id(doomed.id)
            assert tracked is not None
            assert await repo.delete_all_for_user(user_id) == [doomed.id]
            assert uow.identity_map.get_clean(repo._scope, tracked.id) is None


class TestSequences:
    async def test_next_id_draws_from_the_sequence(self, pg) -> None:
        async with pg() as uow:
            repo = SequencedOrders(uow)

            first, second = await repo.next_id(), await repo.next_id()

            assert (first, second) == (1, 2)
