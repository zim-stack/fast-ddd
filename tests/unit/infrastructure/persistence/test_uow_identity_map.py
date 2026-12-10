from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from fast_ddd.application.ports.exceptions import UnitOfWorkStateError
from fast_ddd.domain.events import DomainEvent
from fast_ddd.infrastructure.persistence.uow_identity_map import (
    RecordedEvent,
    Status,
    UowIdentityMap,
    capture_snapshot,
)

from .domain_models import (
    InvariantViolation,
    Invoice,
    InvoiceSnapshot,
    Order,
    OrderRenamed,
    OrderSnapshot,
    Token,
    TokenSnapshot,
)
from .fakes import (
    InvoiceMapper,
    InvoiceRow,
    OrderMapper,
    OrderRow,
    TokenMapper,
    TokenRow,
)

ORDER_SCOPE = OrderMapper().identity_scope
INVOICE_SCOPE = InvoiceMapper().identity_scope


def make_order(id_: int = 1, customer: str = "ann") -> Order:
    return Order(OrderSnapshot(id=id_, customer=customer))


@pytest.fixture
def imap() -> UowIdentityMap:
    return UowIdentityMap(lambda: True)


class TestRegistration:
    def test_new_aggregates_are_tracked_as_new(self, imap: UowIdentityMap) -> None:
        order = make_order()
        imap.register_new(order, OrderMapper())

        entry = imap.get_entry(ORDER_SCOPE, 1)
        assert entry is not None and entry.status is Status.NEW and entry.agg is order

    def test_adding_the_same_aggregate_twice_is_rejected(
        self, imap: UowIdentityMap
    ) -> None:
        imap.register_new(make_order(), OrderMapper())

        with pytest.raises(ValueError, match="already tracked as NEW"):
            imap.register_new(make_order(), OrderMapper())

    def test_registering_outside_a_transaction_is_rejected(self) -> None:
        imap = UowIdentityMap(lambda: False)

        with pytest.raises(RuntimeError, match="no active transaction"):
            imap.register_new(make_order(), OrderMapper())
        with pytest.raises(RuntimeError, match="no active transaction"):
            imap.register_removed(make_order(), OrderMapper())

    def test_loading_outside_a_transaction_is_rejected(self) -> None:
        # A loaded aggregate changed outside a transaction would never be written.
        imap = UowIdentityMap(lambda: False)

        with pytest.raises(UnitOfWorkStateError, match="no active transaction"):
            imap.register_clean(make_order(), OrderRow(1, "ann"), OrderMapper())

        assert list(imap.values()) == []

    def test_registration_errors_are_state_errors_and_still_runtime_errors(
        self,
    ) -> None:
        imap = UowIdentityMap(lambda: False)

        with pytest.raises(RuntimeError):
            imap.register_new(make_order(), OrderMapper())
        with pytest.raises(UnitOfWorkStateError):
            imap.register_removed(make_order(), OrderMapper())

    def test_a_tracked_aggregate_cannot_be_registered_as_loaded(
        self, imap: UowIdentityMap
    ) -> None:
        order = make_order()
        imap.register_removed(order, OrderMapper())

        with pytest.raises(ValueError, match="already tracked as REMOVED"):
            imap.register_clean(order, OrderRow(1, "ann"), OrderMapper())


class TestScopedIds:
    def test_equal_ids_of_different_aggregate_types_do_not_collide(
        self, imap: UowIdentityMap
    ) -> None:
        imap.register_new(make_order(1), OrderMapper())
        imap.register_new(Invoice(InvoiceSnapshot(id=1, number="A-1")), InvoiceMapper())
        order_entry = imap.get_entry(ORDER_SCOPE, 1)
        invoice_entry = imap.get_entry(INVOICE_SCOPE, 1)
        assert order_entry is not None
        assert invoice_entry is not None
        assert order_entry.agg.__class__ is Order
        assert invoice_entry.agg.__class__ is Invoice
        assert len(list(imap.values())) == 2

    def test_lookup_needs_the_right_scope(self, imap: UowIdentityMap) -> None:
        order = make_order()
        imap.register_clean(order, OrderRow(1, "ann"), OrderMapper())

        assert imap.get_clean(ORDER_SCOPE, 1) is order
        assert imap.get_clean(INVOICE_SCOPE, 1) is None

    def test_value_object_style_ids_work_as_keys(self, imap: UowIdentityMap) -> None:
        token = Token(
            TokenSnapshot(
                id=uuid4(), user_id=uuid4(), token="t", expires_at=datetime.now(UTC)
            )
        )
        imap.register_clean(
            token,
            TokenRow(token.id, token.to_snapshot().user_id, "t", datetime.now(UTC)),
            TokenMapper(),
        )

        assert imap.get_clean(TokenMapper().identity_scope, token.id) is token


class TestLookups:
    def test_get_clean_only_returns_loaded_aggregates(
        self, imap: UowIdentityMap
    ) -> None:
        imap.register_new(make_order(1), OrderMapper())
        imap.register_clean(make_order(2), OrderRow(2, "ann"), OrderMapper())
        imap.register_removed(make_order(3), OrderMapper())

        assert imap.get_clean(ORDER_SCOPE, 1) is None
        assert imap.get_clean(ORDER_SCOPE, 2) is not None
        assert imap.get_clean(ORDER_SCOPE, 3) is None

    def test_removed_aggregates_are_reported_as_removed(
        self, imap: UowIdentityMap
    ) -> None:
        order = make_order()
        imap.register_clean(order, OrderRow(1, "ann"), OrderMapper())
        assert not imap.is_removed(ORDER_SCOPE, 1)

        imap.register_removed(order, OrderMapper())

        assert imap.is_removed(ORDER_SCOPE, 1)
        assert imap.get_clean(ORDER_SCOPE, 1) is None  # a removal is never resurrected

    def test_removing_a_loaded_aggregate_keeps_its_stored_object(
        self, imap: UowIdentityMap
    ) -> None:
        row = OrderRow(1, "ann")
        order = make_order()
        imap.register_clean(order, row, OrderMapper())
        imap.register_removed(order, OrderMapper())
        entry = imap.get_entry(ORDER_SCOPE, 1)
        assert entry is not None
        assert entry.orm is row

    def test_removing_an_aggregate_added_in_the_same_unit_has_nothing_to_delete(
        self, imap: UowIdentityMap
    ) -> None:
        order = make_order()
        imap.register_new(order, OrderMapper())
        imap.register_removed(order, OrderMapper())

        entry = imap.get_entry(ORDER_SCOPE, 1)
        assert entry is not None
        assert entry.status is Status.REMOVED and entry.orm is None


class TestChangeDetection:
    def test_an_untouched_loaded_aggregate_has_not_changed(
        self, imap: UowIdentityMap
    ) -> None:
        imap.register_clean(make_order(), OrderRow(1, "ann"), OrderMapper())
        entry = imap.get_entry(ORDER_SCOPE, 1)
        assert entry is not None
        assert not imap.has_changed(entry)

    def test_a_modified_aggregate_has_changed(self, imap: UowIdentityMap) -> None:
        order = make_order()
        imap.register_clean(order, OrderRow(1, "ann"), OrderMapper())

        order.rename("bob")
        entry = imap.get_entry(ORDER_SCOPE, 1)
        assert entry is not None
        assert imap.has_changed(entry)

    def test_a_change_inside_an_inner_entity_is_detected(
        self, imap: UowIdentityMap
    ) -> None:
        order = make_order()
        order.add_line("book", 1)
        imap.register_clean(order, OrderRow(1, "ann"), OrderMapper())

        order.lines[0].change_quantity(5)
        entry = imap.get_entry(ORDER_SCOPE, 1)
        assert entry is not None
        assert imap.has_changed(entry)

    def test_changing_a_value_back_is_not_a_change(self, imap: UowIdentityMap) -> None:
        order = make_order()
        imap.register_clean(order, OrderRow(1, "ann"), OrderMapper())

        order.rename("bob")
        order.rename("ann")
        entry = imap.get_entry(ORDER_SCOPE, 1)
        assert entry is not None
        assert not imap.has_changed(entry)

    def test_only_loaded_aggregates_can_have_changed(
        self, imap: UowIdentityMap
    ) -> None:
        imap.register_new(make_order(), OrderMapper())
        entry = imap.get_entry(ORDER_SCOPE, 1)
        assert entry is not None
        assert not imap.has_changed(entry)

    def test_detection_does_not_validate_invariants(self, imap: UowIdentityMap) -> None:
        # Legacy data that breaks a rule must not make a mere read fail.
        order = Order(OrderSnapshot(id=1, customer=""))
        imap.register_clean(order, OrderRow(1, ""), OrderMapper())
        entry = imap.get_entry(ORDER_SCOPE, 1)
        assert entry is not None
        assert not imap.has_changed(entry)
        with pytest.raises(InvariantViolation):
            order.to_snapshot()  # writing would still be refused

    def test_capture_snapshot_skips_validation(self) -> None:
        order = Order(OrderSnapshot(id=1, customer=""))

        assert capture_snapshot(order) == OrderSnapshot(id=1, customer="")

    def test_rebaseline_accepts_the_current_state(self, imap: UowIdentityMap) -> None:
        order = make_order()
        imap.register_clean(order, OrderRow(1, "ann"), OrderMapper())
        order.rename("bob")
        entry = imap.get_entry(ORDER_SCOPE, 1)
        assert entry is not None
        imap.rebaseline(entry)

        assert not imap.has_changed(entry)


class TestEviction:
    def test_loaded_and_removed_entries_are_evicted(self, imap: UowIdentityMap) -> None:
        imap.register_clean(make_order(1), OrderRow(1, "a"), OrderMapper())
        imap.register_removed(make_order(2), OrderMapper())

        evicted = imap.evict(ORDER_SCOPE, [1, 2, 99])

        assert sorted(evicted) == [1, 2]  # 99 was not tracked
        assert list(imap.values()) == []

    def test_new_entries_are_never_evicted(self, imap: UowIdentityMap) -> None:
        imap.register_new(make_order(1), OrderMapper())

        assert imap.evict(ORDER_SCOPE, [1]) == []
        assert imap.get_entry(ORDER_SCOPE, 1) is not None

    def test_eviction_is_scoped(self, imap: UowIdentityMap) -> None:
        imap.register_clean(make_order(1), OrderRow(1, "a"), OrderMapper())
        imap.register_clean(
            Invoice(InvoiceSnapshot(id=1, number="x")),
            InvoiceRow(1, "x"),
            InvoiceMapper(),
        )

        imap.evict(ORDER_SCOPE, [1])

        assert imap.get_entry(INVOICE_SCOPE, 1) is not None

    def test_events_of_evicted_aggregates_are_dropped(
        self, imap: UowIdentityMap
    ) -> None:
        order = make_order()
        imap.register_clean(order, OrderRow(1, "ann"), OrderMapper())
        order.rename("bob")

        imap.evict(ORDER_SCOPE, [1])

        assert imap.pull_domain_events() == []


class TestUnitOfWorkApi:
    def test_domain_events_of_every_tracked_aggregate_are_collected(
        self, imap: UowIdentityMap
    ) -> None:
        a, b = make_order(1), make_order(2)
        a.rename("x")
        b.rename("y")
        imap.register_new(a, OrderMapper())
        imap.register_removed(b, OrderMapper())

        events = imap.pull_domain_events()
        order_events = [e for e in events if isinstance(e, OrderRenamed)]
        assert len(order_events) == len(events)  # every event is an order event
        assert sorted(e.order_id for e in order_events) == [1, 2]
        assert imap.pull_domain_events() == []  # pulling clears them

    def test_inserted_for_events_is_scoped_and_unique(
        self, imap: UowIdentityMap
    ) -> None:
        order = make_order()
        imap.register_inserted_for_events(order, OrderMapper())

        entry = imap.get_entry(ORDER_SCOPE, 1)
        assert entry is not None
        assert entry.status is Status.INSERTED_FOR_EVENTS_ONLY and entry.mapper is None
        with pytest.raises(ValueError, match="cannot also register"):
            imap.register_inserted_for_events(order, OrderMapper())

    def test_pending_writes_counts_new_and_removed_only(
        self, imap: UowIdentityMap
    ) -> None:
        assert not imap.has_pending_writes
        imap.register_clean(make_order(1), OrderRow(1, "a"), OrderMapper())
        assert not imap.has_pending_writes
        imap.register_new(make_order(2), OrderMapper())
        assert imap.has_pending_writes

    def test_clear_forgets_everything(self, imap: UowIdentityMap) -> None:
        imap.register_new(make_order(), OrderMapper())
        imap.clear()

        assert list(imap.values()) == []


@dataclass(frozen=True, kw_only=True)
class Stamped(DomainEvent):
    label: str


def stamped(label: str, seconds: int) -> Stamped:
    return Stamped(
        label=label,
        occurred_at=datetime(2030, 1, 1, tzinfo=UTC) + timedelta(seconds=seconds),
    )


def order_with(id_: int, *events: Stamped) -> Order:
    order = make_order(id_)
    for event in events:
        order.record_event(event)
    return order


def labels(events: list[RecordedEvent]) -> list[str]:
    return [e.event.label for e in events if isinstance(e.event, Stamped)]


class TestEventOrdering:
    """Each aggregate's own order is kept; across aggregates events merge by time."""

    def test_events_of_different_aggregates_are_interleaved_by_time(
        self, imap: UowIdentityMap
    ) -> None:
        imap.register_new(
            order_with(1, stamped("a1", 1), stamped("a3", 3)), OrderMapper()
        )
        imap.register_new(order_with(2, stamped("b2", 2)), OrderMapper())

        assert labels(imap.pull_recorded_events()) == ["a1", "b2", "a3"]

    def test_registration_order_does_not_override_time(
        self, imap: UowIdentityMap
    ) -> None:
        imap.register_new(
            order_with(1, stamped("late", 9)), OrderMapper()
        )  # registered first
        imap.register_new(order_with(2, stamped("early", 1)), OrderMapper())

        assert labels(imap.pull_recorded_events()) == ["early", "late"]

    def test_an_aggregates_own_order_survives_a_clock_that_steps_back(
        self, imap: UowIdentityMap
    ) -> None:
        # A plain sort by time would put a_second (t=1) before a_first (t=5).
        imap.register_new(
            order_with(1, stamped("a_first", 5), stamped("a_second", 1)), OrderMapper()
        )
        imap.register_new(order_with(2, stamped("b", 3)), OrderMapper())

        assert labels(imap.pull_recorded_events()) == ["b", "a_first", "a_second"]

    def test_ties_go_to_the_aggregate_registered_first(
        self, imap: UowIdentityMap
    ) -> None:
        imap.register_new(order_with(1, stamped("a", 4)), OrderMapper())
        imap.register_new(order_with(2, stamped("b", 4)), OrderMapper())

        assert labels(imap.pull_recorded_events()) == ["a", "b"]

    def test_events_without_a_timestamp_keep_registration_order(
        self, imap: UowIdentityMap
    ) -> None:
        first, second = make_order(1), make_order(2)
        first.rename("x")  # plain events: no occurred_at
        second.rename("y")
        imap.register_new(first, OrderMapper())
        imap.register_new(second, OrderMapper())

        assert [e.aggregate_id for e in imap.pull_recorded_events()] == ["1", "2"]

    def test_naive_timestamps_are_treated_as_utc(self, imap: UowIdentityMap) -> None:
        naive = Stamped(label="naive", occurred_at=datetime(2030, 1, 1, 0, 0, 2))
        imap.register_new(order_with(1, naive), OrderMapper())
        imap.register_new(order_with(2, stamped("aware", 1)), OrderMapper())

        assert labels(imap.pull_recorded_events()) == ["aware", "naive"]

    def test_each_event_remembers_its_aggregate(self, imap: UowIdentityMap) -> None:
        imap.register_new(order_with(42, stamped("x", 1)), OrderMapper())

        (recorded,) = imap.pull_recorded_events()

        assert (recorded.aggregate_type, recorded.aggregate_id) == ("Order", "42")

    def test_pulling_clears_the_events(self, imap: UowIdentityMap) -> None:
        imap.register_new(order_with(1, stamped("x", 1)), OrderMapper())
        imap.pull_recorded_events()

        assert imap.pull_recorded_events() == []

    def test_pull_domain_events_uses_the_same_order(self, imap: UowIdentityMap) -> None:
        imap.register_new(order_with(1, stamped("a", 2)), OrderMapper())
        imap.register_new(order_with(2, stamped("b", 1)), OrderMapper())

        events = imap.pull_domain_events()

        assert [e.label for e in events if isinstance(e, Stamped)] == ["b", "a"]
