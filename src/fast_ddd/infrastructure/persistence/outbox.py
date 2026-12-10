"""Writes domain events destined for other systems into the outbox."""

from collections.abc import Sequence

from fast_ddd.application.ports.outbox import (
    EventSerializer,
    IntegrationEventMapper,
    OutboxRecord,
)
from fast_ddd.infrastructure.event_serializer import JsonEventSerializer
from fast_ddd.infrastructure.persistence.uow_identity_map import RecordedEvent


class OutboxWriter:
    """Turns the domain events of a transaction into outbox records.

    Give one to a unit of work to switch the outbox on. The unit of work calls
    `records_for` with the events its aggregates recorded and stores the result
    in the same transaction as the aggregates themselves, so either both are
    committed or neither is.

    Args:
        mapper: Decides which domain events leave the service and in what
            form. Events it maps to `None` stay internal.
        serializer: Converts integration events to JSON-compatible payloads.
            Defaults to `JsonEventSerializer`.
    """

    def __init__(
        self,
        mapper: IntegrationEventMapper,
        serializer: EventSerializer | None = None,
    ) -> None:
        self._mapper = mapper
        self._serializer: EventSerializer = serializer or JsonEventSerializer()

    def records_for(self, recorded: Sequence[RecordedEvent]) -> list[OutboxRecord]:
        """Map and serialize events, keeping their order.

        Each record remembers the aggregate that recorded the event, so
        consumers can partition or order per aggregate.
        """
        records: list[OutboxRecord] = []
        for item in recorded:
            integration = self._mapper.to_integration_event(item.event)
            if integration is None:
                continue
            records.append(
                OutboxRecord(
                    event_type=integration.event_type,
                    payload=self._serializer.dump(integration),
                    aggregate_type=item.aggregate_type,
                    aggregate_id=item.aggregate_id,
                )
            )
        return records
