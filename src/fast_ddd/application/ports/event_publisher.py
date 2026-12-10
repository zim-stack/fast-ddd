"""Port the unit of work uses to announce committed domain events."""

from collections.abc import Sequence
from typing import Protocol

from fast_ddd.domain.events import DomainEvent


class EventPublisher(Protocol):
    """Hands committed domain events to in-process subscribers.

    The unit of work calls `publish_all` **after** the transaction committed,
    so subscribers always see committed data. Implementations should return
    quickly: enqueue the events and let workers run the handlers, rather than
    running long handlers inside this call, because the use case that
    produced the events is waiting on it. Whether to block, time out or drop
    when the queue is full is the publisher's policy, not the unit of work's.

    Any object with a compatible `publish_all` satisfies this protocol, so an
    existing event bus can be passed as is.
    """

    async def publish_all(self, events: Sequence[DomainEvent]) -> None: ...
