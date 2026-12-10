"""Transactional outbox storage for SQLAlchemy.

Add `OutboxMixin` to a model of your own, then give your unit of work that model
as `outbox_orm_cls` and an `OutboxWriter`:

    class OutboxORM(OutboxMixin, Base):
        __tablename__ = "outbox"

    class MyUow(AlchemyUnitOfWork):
        outbox_orm_cls = OutboxORM
"""

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol
from uuid import UUID

from sqlalchemy import JSON, DateTime, Select, String, Uuid, func, select, update
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from fast_ddd.application.ports.outbox import OutboxRecord, OutboxRepository
from fast_ddd.application.ports.repository import UnsupportedCapabilityError
from fast_ddd.infrastructure.persistence.sqlalchemy.dialects import capabilities_for


class OutboxMixin:
    """Columns of an outbox table. Combine it with your own declarative base.

    The payload is `JSONB` on PostgreSQL and a generic JSON column elsewhere.
    `created_at` is assigned when the record is written and decides the order
    the relay publishes in (oldest first, ties broken by `id`).

    Note:
        Add an index suited to your relay's query, typically on
        `dispatched_at` and `created_at`; the mixin does not choose one for you
        because the best index differs per database.
    """

    id: Mapped[UUID] = mapped_column(Uuid(), primary_key=True)
    event_type: Mapped[str] = mapped_column(String(255))
    payload: Mapped[dict[str, Any]] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql")
    )
    aggregate_type: Mapped[str | None] = mapped_column(String(255), default=None)
    aggregate_id: Mapped[str | None] = mapped_column(String(255), default=None)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        server_default=func.now(),
    )
    dispatched_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )


class _HasSession(Protocol):
    @property
    def session(self) -> AsyncSession: ...


class AlchemyOutboxRepository(OutboxRepository):
    """Stores outbox records through the session of a unit of work.

    Records are written as plain rows and are never tracked by the unit of
    work: writing them cannot raise domain events.

    Args:
        uow: The unit of work whose transaction the repository joins. The
            session is read on every call, so using the repository after the
            transaction ended raises.
        orm_cls: A model built from `OutboxMixin`.
    """

    def __init__(self, uow: _HasSession, orm_cls: type[Any]) -> None:
        self._uow = uow
        self._orm_cls = orm_cls

    @property
    def _session(self) -> AsyncSession:
        return self._uow.session

    async def insert_all(self, records: Sequence[OutboxRecord]) -> None:
        """Store records in the current transaction, preserving their order.

        The relay publishes oldest first by `created_at` and breaks ties by
        `id`, which is random. Two records written in the same clock tick would
        therefore be relayed in an arbitrary order, so each record is stamped one
        microsecond after the previous one: the order the records were given in
        is the order they are published in.
        """
        if not records:
            return
        start = datetime.now(UTC)
        self._session.add_all(
            [
                self._orm_cls(
                    id=record.id,
                    event_type=record.event_type,
                    payload=record.payload,
                    aggregate_type=record.aggregate_type,
                    aggregate_id=record.aggregate_id,
                    created_at=start + timedelta(microseconds=position),
                )
                for position, record in enumerate(records)
            ]
        )
        await self._session.flush()

    async def fetch_undispatched(self, limit: int) -> list[OutboxRecord]:
        """Return the oldest undispatched records, locked for this transaction.

        With `FOR UPDATE SKIP LOCKED` where the database has it (PostgreSQL), so
        parallel relays take different rows. SQLite runs one writer at a time,
        so a plain select is safe there for a single relay.

        Raises:
            UnsupportedCapabilityError: On a database that has neither, because
                parallel relays could then publish the same record twice.
        """
        orm = self._orm_cls
        stmt = (
            select(orm)
            .where(orm.dispatched_at.is_(None))
            .order_by(orm.created_at, orm.id)
            .limit(limit)
        )
        rows = (await self._session.execute(self._lock(stmt))).scalars().all()
        return [
            OutboxRecord(
                id=row.id,
                event_type=row.event_type,
                payload=row.payload,
                aggregate_type=row.aggregate_type,
                aggregate_id=row.aggregate_id,
                created_at=row.created_at,
                dispatched_at=row.dispatched_at,
            )
            for row in rows
        ]

    def _lock(self, stmt: Select[Any]) -> Select[Any]:
        dialect = self._session.get_bind().dialect.name
        capabilities = capabilities_for(dialect)
        if capabilities.skip_locked:
            return stmt.with_for_update(skip_locked=True)
        if capabilities.serializes_writers:
            return stmt
        raise UnsupportedCapabilityError(
            f"{dialect} has no SKIP LOCKED, so the outbox cannot be relayed safely"
        )

    async def mark_dispatched(self, ids: Sequence[UUID], now: datetime) -> None:
        if not ids:
            return
        orm = self._orm_cls
        await self._session.execute(
            update(orm).where(orm.id.in_(list(ids))).values(dispatched_at=now)
        )
        await self._session.flush()
