"""The outbox relay primitive: publish what the outbox holds.

The library provides one *batch* (`relay_once`). Running it forever (the poll
loop, its interval, process entry point, scheduling, metrics, alerting) is a
deployment concern and deliberately not part of the library.
"""

from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from datetime import UTC, datetime
from typing import Protocol

from fast_ddd.application.ports.outbox import OutboxPublisher, OutboxRepository


class OutboxCapableUow(Protocol):
    """A unit of work that exposes its outbox storage as `outbox`."""

    @property
    def outbox(self) -> OutboxRepository: ...


async def relay_once(
    uow_factory: Callable[[], AbstractAsyncContextManager[OutboxCapableUow]],
    publisher: OutboxPublisher,
    *,
    batch_size: int = 100,
) -> int:
    """Publish one batch of undispatched outbox records.

    In ONE transaction it fetches up to `batch_size` records (locked where the
    database supports it, so parallel relays take different records), publishes
    each of them, and only then marks them dispatched. If any publish raises,
    the transaction rolls back and nothing is marked, so every record of the
    batch is retried.

    That makes delivery **at-least-once**: a crash between publishing and the
    commit republishes the batch. Consumers must deduplicate on
    `OutboxRecord.id`. The price of the simple design is a transaction held
    open while publishing, so keep `batch_size` modest.

    Args:
        uow_factory: Creates a fresh unit of work whose `outbox` is bound to it.
        publisher: Sends one record to the outside world.
        batch_size: Maximum number of records per call.

    Returns:
        How many records were published (`0` means the outbox is drained).
    """
    async with uow_factory() as uow:
        records = await uow.outbox.fetch_undispatched(batch_size)
        if not records:
            return 0
        for record in records:
            await publisher.publish(record)  # publish BEFORE marking dispatched
        await uow.outbox.mark_dispatched([r.id for r in records], datetime.now(UTC))
    return len(records)
