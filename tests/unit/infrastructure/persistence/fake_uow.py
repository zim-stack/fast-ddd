"""A scripted backend for testing `UnitOfWorkBase` without any database.

`FakeUow` records every backend hook in `log` and can be told to fail at a
chosen step, so each lifecycle and failure path can be tested deterministically.
"""

import asyncio
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from fast_ddd.application.ports.outbox import (
    IntegrationEvent,
    IntegrationEventMapper,
    OutboxRecord,
    OutboxRepository,
)
from fast_ddd.domain.events import DomainEvent
from fast_ddd.infrastructure.persistence.outbox import OutboxWriter
from fast_ddd.infrastructure.persistence.uow_base import (
    DispatchErrorCallback,
    UnitOfWorkBase,
)

from .domain_models import Order, OrderSnapshot
from .fakes import OrderMapper


@dataclass(frozen=True, kw_only=True)
class Ping(DomainEvent):
    """A domain event the tests record on aggregates."""

    label: str = ""


@dataclass(frozen=True, kw_only=True)
class Internal(DomainEvent):
    """A domain event that `PingMapper` keeps inside the service."""


@dataclass(frozen=True, kw_only=True)
class PingV1:
    """The integration event `PingMapper` publishes for a `Ping`."""

    label: str
    event_type: str = "ping.v1"


class PingMapper(IntegrationEventMapper):
    """Maps `Ping` to `PingV1` and keeps every other event internal."""

    def to_integration_event(self, event: DomainEvent) -> IntegrationEvent | None:
        if isinstance(event, Ping):
            return PingV1(label=event.label)
        return None


def ping_writer() -> OutboxWriter:
    return OutboxWriter(PingMapper())


class FakeSession:
    """Stands in for a backend session; the base class only passes it around."""


class FakeOutbox(OutboxRepository):
    """Records what the unit of work writes to the outbox."""

    def __init__(self, log: list[str], fail: bool = False) -> None:
        self._log = log
        self._fail = fail
        self.records: list[OutboxRecord] = []

    async def insert_all(self, records: Sequence[OutboxRecord]) -> None:
        self._log.append("outbox")
        if self._fail:
            raise RuntimeError("outbox failed")
        self.records.extend(records)

    async def fetch_undispatched(self, limit: int) -> list[OutboxRecord]:
        raise NotImplementedError

    async def mark_dispatched(self, ids: Sequence[UUID], now: datetime) -> None:
        raise NotImplementedError


class FakePublisher:
    """An `EventPublisher` that records what it was given."""

    def __init__(self, log: list[str], error: BaseException | None = None) -> None:
        self._log = log
        self._error = error
        self.batches: list[list[DomainEvent]] = []

    async def publish_all(self, events: Sequence[DomainEvent]) -> None:
        self._log.append("publish")
        if self._error is not None:
            raise self._error
        self.batches.append(list(events))


class FakeUow(UnitOfWorkBase[FakeSession]):
    """A unit of work whose backend is a list of log lines.

    Args:
        log: Shared with fakes that should log in the same timeline.
        fail_at: Name of the hook that raises (`open`, `flush`, `outbox`,
            `commit`, `rollback`, `close`, `verify`), or `None`.
        error: What the failing hook raises.
        translate: Result of `_translate_error`, by failure.
        rollback_delay: Seconds a rollback takes, to test cancellation.
    """

    def __init__(
        self,
        *,
        log: list[str] | None = None,
        fail_at: str | None = None,
        error: BaseException | None = None,
        translate: Callable[[BaseException], Exception | None] | None = None,
        rollback_delay: float = 0,
        publisher: FakePublisher | None = None,
        writer: OutboxWriter | None = None,
        on_dispatch_error: DispatchErrorCallback | None = None,
    ) -> None:
        self.log = log if log is not None else []
        super().__init__(
            outbox_writer=writer,
            event_publisher=publisher,
            on_dispatch_error=on_dispatch_error,
        )
        self.fail_at = fail_at
        self.error = error if error is not None else RuntimeError(f"{fail_at} failed")
        self.translate = translate
        self.rollback_delay = rollback_delay
        self.outbox = FakeOutbox(self.log, fail=fail_at == "outbox")

    def _step(self, name: str) -> None:
        self.log.append(name)
        if self.fail_at == name:
            raise self.error

    async def _open(self) -> None:
        self._step("open")
        self._session = FakeSession()

    async def _flush(self) -> None:
        self._step("flush")

    async def _commit(self) -> None:
        self._step("commit")

    async def _rollback(self) -> None:
        self.log.append("rollback")
        await asyncio.sleep(self.rollback_delay)
        self.log.append("rollback-done")
        if self.fail_at == "rollback":
            raise self.error

    async def _close(self) -> None:
        self._step("close")

    async def _verify_closed(self) -> None:
        self._step("verify")

    def _outbox_repository(self) -> OutboxRepository:
        return self.outbox

    def _translate_error(self, failure: BaseException) -> Exception | None:
        return self.translate(failure) if self.translate is not None else None


def order_with_events(id_: int, *events: DomainEvent) -> Order:
    """An order that has already recorded the given events."""
    order = Order(OrderSnapshot(id=id_, customer="c"))
    for event in events:
        order.record_event(event)
    return order


def register(uow: FakeUow, order: Order) -> None:
    """Track an order in the unit of work's identity map (as `add()` would)."""
    uow.identity_map.register_new(order, OrderMapper())
