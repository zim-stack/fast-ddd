"""AlchemyOutboxRepository's own logic, with a fake session (no database)."""

from datetime import UTC, datetime
from typing import Any, cast

import pytest

from fast_ddd.application.ports.outbox import OutboxRecord
from fast_ddd.infrastructure.persistence.sqlalchemy import outbox as outbox_module
from fast_ddd.infrastructure.persistence.sqlalchemy.outbox import (
    AlchemyOutboxRepository,
    OutboxMixin,
)

FROZEN = datetime(2030, 5, 6, 7, 8, 9, tzinfo=UTC)


class Row(OutboxMixin):
    """Stands in for an outbox model: keeps whatever it is constructed with."""

    def __init__(self, **values: Any) -> None:
        self.__dict__.update(values)


class FakeSession:
    def __init__(self) -> None:
        self.added: list[Row] = []
        self.flushes = 0
        self.executed: list[object] = []

    def add_all(self, rows: list[Row]) -> None:
        self.added.extend(rows)

    async def flush(self) -> None:
        self.flushes += 1

    async def execute(self, statement: object) -> None:
        self.executed.append(statement)


class FakeUow:
    def __init__(self, session: FakeSession) -> None:
        self.session = session


def repository(session: FakeSession) -> AlchemyOutboxRepository:
    return AlchemyOutboxRepository(cast(Any, FakeUow(session)), Row)


def records(count: int) -> list[OutboxRecord]:
    return [OutboxRecord(event_type=f"e{i}", payload={"i": i}) for i in range(count)]


class TestInsertAll:
    async def test_records_become_rows_with_their_fields(self) -> None:
        session = FakeSession()
        source = OutboxRecord(
            event_type="x.v1",
            payload={"a": 1},
            aggregate_type="Order",
            aggregate_id="7",
        )

        await repository(session).insert_all([source])

        (row,) = session.added
        assert (row.id, row.event_type, row.payload) == (source.id, "x.v1", {"a": 1})
        assert (row.aggregate_type, row.aggregate_id) == ("Order", "7")

    async def test_rows_are_flushed_in_the_current_transaction(self) -> None:
        session = FakeSession()

        await repository(session).insert_all(records(2))

        assert session.flushes == 1

    async def test_the_order_given_is_the_order_stored(self) -> None:
        session = FakeSession()

        await repository(session).insert_all(records(4))

        assert [row.event_type for row in session.added] == ["e0", "e1", "e2", "e3"]

    async def test_timestamps_increase_even_when_the_clock_does_not_tick(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # With a frozen clock every record would share one `created_at`, and the
        # relay would then order them by their random ids.
        class FrozenDatetime(datetime):
            @classmethod
            def now(cls, tz: Any = None) -> "FrozenDatetime":
                return cls.fromtimestamp(FROZEN.timestamp(), tz)

        monkeypatch.setattr(outbox_module, "datetime", FrozenDatetime)
        session = FakeSession()

        await repository(session).insert_all(records(5))

        stamps = [row.created_at for row in session.added]
        assert stamps == sorted(stamps) and len(set(stamps)) == 5
        assert (stamps[1] - stamps[0]).microseconds == 1

    async def test_no_records_means_no_work(self) -> None:
        session = FakeSession()

        await repository(session).insert_all([])

        assert session.added == [] and session.flushes == 0


class TestMarkDispatched:
    async def test_no_ids_means_no_statement(self) -> None:
        session = FakeSession()

        await repository(session).mark_dispatched([], FROZEN)

        assert session.executed == [] and session.flushes == 0
