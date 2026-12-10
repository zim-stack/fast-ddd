from dataclasses import dataclass

from fast_ddd.application.ports.outbox import IntegrationEvent, IntegrationEventMapper
from fast_ddd.domain.events import DomainEvent
from fast_ddd.infrastructure.persistence.outbox import OutboxWriter
from fast_ddd.infrastructure.persistence.uow_identity_map import RecordedEvent

from .fake_uow import Internal, Ping, PingMapper, PingV1


@dataclass(frozen=True, kw_only=True)
class CountingSerializer:
    calls: list[str]

    def dump(self, event: IntegrationEvent) -> dict[str, object]:
        self.calls.append(event.event_type)
        return {"custom": True}


def recorded(event: DomainEvent, type_: str = "Order", id_: str = "1") -> RecordedEvent:
    return RecordedEvent(event, type_, id_)


class TestRecordsFor:
    def test_mapped_events_become_records_in_order(self) -> None:
        writer = OutboxWriter(PingMapper())

        records = writer.records_for(
            [recorded(Ping(label="a")), recorded(Ping(label="b"))]
        )

        assert [r.payload["label"] for r in records] == ["a", "b"]
        assert {r.event_type for r in records} == {"ping.v1"}

    def test_events_the_mapper_keeps_internal_are_skipped(self) -> None:
        writer = OutboxWriter(PingMapper())

        records = writer.records_for(
            [recorded(Internal()), recorded(Ping(label="kept"))]
        )

        assert [r.payload["label"] for r in records] == ["kept"]

    def test_each_record_remembers_the_aggregate(self) -> None:
        writer = OutboxWriter(PingMapper())

        (record,) = writer.records_for([recorded(Ping(label="a"), "Invoice", "99")])

        assert (record.aggregate_type, record.aggregate_id) == ("Invoice", "99")

    def test_every_record_gets_its_own_id(self) -> None:
        writer = OutboxWriter(PingMapper())

        records = writer.records_for(
            [recorded(Ping(label="a")), recorded(Ping(label="a"))]
        )

        assert records[0].id != records[1].id

    def test_nothing_in_nothing_out(self) -> None:
        assert OutboxWriter(PingMapper()).records_for([]) == []

    def test_a_custom_serializer_is_used(self) -> None:
        calls: list[str] = []
        writer = OutboxWriter(PingMapper(), CountingSerializer(calls=calls))

        (record,) = writer.records_for([recorded(Ping(label="a"))])

        assert record.payload == {"custom": True} and calls == ["ping.v1"]

    def test_the_mapper_decides_the_event_type(self) -> None:
        class Renaming(IntegrationEventMapper):
            def to_integration_event(
                self, event: DomainEvent
            ) -> IntegrationEvent | None:
                return PingV1(label="x", event_type="renamed.v2")

        (record,) = OutboxWriter(Renaming()).records_for([recorded(Ping(label="a"))])

        assert record.event_type == "renamed.v2"
