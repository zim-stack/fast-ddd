"""Ports of the transactional outbox.

The outbox pattern makes "change the database and announce it" atomic: events
destined for other systems are written to an *outbox* table in the SAME
transaction as the change, and a separate relay later publishes them. A crash
can therefore never leave a committed change without its announcement, or an
announcement without its change. Delivery is at-least-once, so consumers must
tolerate duplicates (deduplicate on the record's `id`).

These are neutral types. A SQL adapter stores records in a table, a document
database adapter would store them in a collection.
"""

from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol
from uuid import UUID, uuid4

from fast_ddd.domain.events import DomainEvent


@dataclass(frozen=True, kw_only=True)
class OutboxRecord:
    """One event waiting to be published to other systems.

    This is a storage-neutral message envelope, not a domain entity: it has no
    business meaning and no invariants, it is bulk-written by the unit of
    work, and it must never be tracked (writing it cannot raise events).

    Attributes:
        event_type: Name consumers route on.
        payload: JSON-compatible content of the integration event.
        id: Unique id; the key consumers deduplicate on. Generated when absent.
        aggregate_type: Class name of the aggregate that recorded the domain
            event, when known. Lets consumers partition per aggregate.
        aggregate_id: That aggregate's id as a string, when known.
        created_at: Set by the storage when the record is written.
        dispatched_at: Set when the relay has published the record.
    """

    event_type: str
    payload: dict[str, Any]
    id: UUID = field(default_factory=uuid4)
    aggregate_type: str | None = None
    aggregate_id: str | None = None
    created_at: datetime | None = None
    dispatched_at: datetime | None = None


class IntegrationEvent(Protocol):
    """An event meant for other systems, as opposed to a domain event.

    Domain events are internal and may change freely; integration events are a
    published contract. Anything with an `event_type` qualifies.
    """

    @property
    def event_type(self) -> str: ...


class IntegrationEventMapper(ABC):
    """Decides which domain events leave the service, and in what form."""

    @abstractmethod
    def to_integration_event(self, event: DomainEvent) -> IntegrationEvent | None:
        """Return the integration event for a domain event, or `None` to keep
        the domain event internal."""
        ...


class EventSerializer(Protocol):
    """Turns an integration event into the JSON-compatible payload stored."""

    def dump(self, event: IntegrationEvent) -> dict[str, Any]: ...


class OutboxRepository(ABC):
    """Storage contract of the outbox."""

    @abstractmethod
    async def insert_all(self, records: Sequence[OutboxRecord]) -> None:
        """Store records inside the current transaction."""
        ...

    @abstractmethod
    async def fetch_undispatched(self, limit: int) -> list[OutboxRecord]:
        """Return up to `limit` records not yet dispatched, oldest first.

        Where the database supports it the rows are locked for the current
        transaction and rows locked by other relays are skipped, so several
        relays can work in parallel without taking the same record.
        """
        ...

    @abstractmethod
    async def mark_dispatched(self, ids: Sequence[UUID], now: datetime) -> None:
        """Mark records as dispatched at `now`."""
        ...


class OutboxPublisher(Protocol):
    """Sends one outbox record to the outside world (a broker, a stream, ...)."""

    async def publish(self, record: OutboxRecord) -> None:
        """Publish the record. Raise if it could not be delivered."""
        ...
