import sqlite3
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
import pytest_asyncio
from sqlalchemy import event
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from fast_ddd.infrastructure.persistence.uow_identity_map import Status, UowIdentityMap

from .models import Base


class StubUow:
    """The part of a unit of work a repository uses: a session and an identity map."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.identity_map = UowIdentityMap(lambda: True)


async def flush(uow: StubUow) -> None:
    """Test stand-in for the unit of work's flush step.

    The real unit of work is covered by its own tests; this only applies what
    the identity map says, so repository and mapper behavior can be tested.
    """
    for entry in uow.identity_map.values():
        assert entry.mapper is not None
        match entry.status:
            case Status.NEW:
                uow.session.add(entry.mapper.agg_to_orm(entry.agg))
            case Status.CLEAN:
                if uow.identity_map.has_changed(entry):
                    entry.mapper.update_orm_from_agg(entry.orm, entry.agg)
            case Status.REMOVED:
                if entry.orm is not None:
                    await uow.session.delete(entry.orm)
            case _:
                raise RuntimeError("unexpected status")
    await uow.session.flush()


async def save(uow: StubUow) -> None:
    """Flush, commit and forget, like a unit of work leaving its block."""
    await flush(uow)
    await uow.session.commit()
    uow.identity_map.clear()


@pytest_asyncio.fixture
async def engine(tmp_path: Path) -> AsyncIterator[AsyncEngine]:
    # A file, so separate sessions really are separate connections.
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'test.db'}")

    @event.listens_for(engine.sync_engine, "connect")
    def _foreign_keys(dbapi_connection: sqlite3.Connection, _record: object) -> None:
        dbapi_connection.execute(
            "PRAGMA foreign_keys=ON"
        )  # SQLite needs this for ON DELETE CASCADE

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield engine
    await engine.dispose()


@pytest.fixture
def session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


@pytest_asyncio.fixture
async def uow(
    session_factory: async_sessionmaker[AsyncSession],
) -> AsyncIterator[StubUow]:
    async with session_factory() as session:
        yield StubUow(session)


@pytest.fixture
def open_uow(session_factory: async_sessionmaker[AsyncSession]):
    """Open further, independent units of work on the same database."""

    @asynccontextmanager
    async def _open() -> AsyncIterator[StubUow]:
        async with session_factory() as session:
            yield StubUow(session)

    return _open
