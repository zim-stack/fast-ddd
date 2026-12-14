from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from datetime import datetime
from uuid import UUID

import pytest

from fast_ddd.application.ports.outbox import OutboxRecord, OutboxRepository
from fast_ddd.infrastructure.persistence.outbox_relay import relay_once


class MemoryOutbox(OutboxRepository):
    def __init__(self, records: list[OutboxRecord]) -> None:
        self.records = records
        self.dispatched: dict[UUID, datetime] = {}
        self.fetch_limits: list[int] = []

    async def insert_all(self, records: Sequence[OutboxRecord]) -> None:
        self.records.extend(records)

    async def fetch_undispatched(self, limit: int) -> list[OutboxRecord]:
        self.fetch_limits.append(limit)
        return [r for r in self.records if r.id not in self.dispatched][:limit]

    async def mark_dispatched(self, ids: Sequence[UUID], now: datetime) -> None:
        for id_ in ids:
            self.dispatched[id_] = now


class MemoryUow:
    def __init__(self, outbox: MemoryOutbox) -> None:
        self.outbox: OutboxRepository = outbox


class Recorder:
    def __init__(self, fail_on: int | None = None) -> None:
        self.published: list[OutboxRecord] = []
        self._fail_on = fail_on

    async def publish(self, record: OutboxRecord) -> None:
        if self._fail_on is not None and len(self.published) == self._fail_on:
            raise ConnectionError("broker down")
        self.published.append(record)


def make_records(count: int) -> list[OutboxRecord]:
    return [OutboxRecord(event_type=f"e{i}", payload={"i": i}) for i in range(count)]


def factory_for(outbox: MemoryOutbox, transactions: list[str] | None = None):
    @asynccontextmanager
    async def factory() -> AsyncIterator[MemoryUow]:
        log = transactions if transactions is not None else []
        log.append("begin")
        try:
            yield MemoryUow(outbox)
        except BaseException:
            log.append("rollback")
            raise
        else:
            log.append("commit")

    return factory


async def test_a_batch_is_published_then_marked() -> None:
    outbox = MemoryOutbox(make_records(3))
    publisher = Recorder()

    count = await relay_once(factory_for(outbox), publisher, batch_size=10)

    assert count == 3
    assert [r.event_type for r in publisher.published] == ["e0", "e1", "e2"]
    assert set(outbox.dispatched) == {r.id for r in outbox.records}


async def test_the_batch_size_limits_one_call() -> None:
    outbox = MemoryOutbox(make_records(5))
    publisher = Recorder()

    assert await relay_once(factory_for(outbox), publisher, batch_size=2) == 2
    assert await relay_once(factory_for(outbox), publisher, batch_size=2) == 2
    assert await relay_once(factory_for(outbox), publisher, batch_size=2) == 1
    assert outbox.fetch_limits == [2, 2, 2]


async def test_an_empty_outbox_publishes_nothing_and_returns_zero() -> None:
    outbox = MemoryOutbox([])
    publisher = Recorder()

    assert await relay_once(factory_for(outbox), publisher) == 0
    assert publisher.published == []


async def test_a_failed_publish_marks_nothing_and_rolls_back() -> None:
    outbox = MemoryOutbox(make_records(3))
    transactions: list[str] = []
    publisher = Recorder(fail_on=1)  # the second record fails

    with pytest.raises(ConnectionError):
        await relay_once(factory_for(outbox, transactions), publisher)

    assert outbox.dispatched == {}  # the whole batch will be retried
    assert transactions == ["begin", "rollback"]


async def test_publishing_happens_before_marking() -> None:
    outbox = MemoryOutbox(make_records(1))
    order: list[str] = []

    class Spy(Recorder):
        async def publish(self, record: OutboxRecord) -> None:
            order.append(f"publish, dispatched so far: {len(outbox.dispatched)}")
            await super().publish(record)

    await relay_once(factory_for(outbox), Spy())

    assert order == ["publish, dispatched so far: 0"]


async def test_everything_happens_in_one_transaction() -> None:
    outbox = MemoryOutbox(make_records(2))
    transactions: list[str] = []

    await relay_once(factory_for(outbox, transactions), Recorder())

    assert transactions == ["begin", "commit"]
