import sqlite3
from collections.abc import AsyncIterator, Callable, Sequence
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from sqlalchemy import Select, event, select
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from fast_ddd.infrastructure.persistence.outbox import OutboxWriter
from fast_ddd.infrastructure.persistence.sqlalchemy.alchemy_uow import AlchemyUowFactory
from tests.integration.persistence.sqlalchemy.app_models import AppUow, PlacedMapper
from tests.integration.persistence.sqlalchemy.graph_models import GraphBase, GraphUow
from tests.unit.infrastructure.persistence.fake_uow import FakePublisher
from tests.unit.infrastructure.persistence.sqlalchemy.models import Base


@pytest_asyncio.fixture
async def engine(tmp_path: Path) -> AsyncIterator[AsyncEngine]:
    """A fresh SQLite database file per test, with foreign keys enforced."""
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'it.db'}")

    @event.listens_for(engine.sync_engine, "connect")
    def _foreign_keys(dbapi_connection: sqlite3.Connection, _record: object) -> None:
        dbapi_connection.execute("PRAGMA foreign_keys=ON")

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await conn.run_sync(GraphBase.metadata.create_all)
    yield engine
    await engine.dispose()


@pytest.fixture
def session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


@pytest.fixture
def publisher() -> FakePublisher:
    return FakePublisher([])


@pytest.fixture
def app_uow(
    session_factory: async_sessionmaker[AsyncSession], publisher: FakePublisher
) -> AlchemyUowFactory[AppUow]:
    """Factory of units of work over the application schema, outbox and publisher on."""
    return AlchemyUowFactory(
        AppUow,
        session_factory,
        outbox_writer=OutboxWriter(PlacedMapper()),
        event_publisher=publisher,
    )


@pytest.fixture
def graph_uow(
    session_factory: async_sessionmaker[AsyncSession],
) -> AlchemyUowFactory[GraphUow]:
    return AlchemyUowFactory(GraphUow, session_factory)


@pytest.fixture
def read(
    session_factory: async_sessionmaker[AsyncSession],
) -> Callable[[Select[Any]], Any]:
    """Run a query in a separate session and return its rows: what is REALLY in the database."""

    async def _read(stmt: Select[Any]) -> Sequence[Any]:
        async with session_factory() as session:
            return (await session.execute(stmt)).all()

    return _read


async def ids(read_rows: Callable[[Select[Any]], Any], orm_cls: Any) -> list[int]:
    """The primary keys stored in a table, sorted."""
    rows = await read_rows(select(orm_cls.id))
    return sorted(row.id for row in rows)
