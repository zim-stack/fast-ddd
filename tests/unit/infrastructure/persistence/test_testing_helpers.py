from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest

from fast_ddd.application.ports.repository import UnsupportedCapabilityError
from fast_ddd.infrastructure.persistence.testing import (
    InMemoryRepository,
    assert_mapper_round_trip,
)

from .domain_models import (
    InvariantViolation,
    LineSnapshot,
    Order,
    OrderSnapshot,
    Token,
    TokenSnapshot,
)
from .fakes import LineRow, OrderMapper, OrderRow, TokenMapper


def make_order(id_: int = 1, customer: str = "ann", *skus: str) -> Order:
    lines = tuple(LineSnapshot(id=i, sku=s, quantity=1) for i, s in enumerate(skus, 1))
    return Order(OrderSnapshot(id=id_, customer=customer, lines=lines))


class TestAssertMapperRoundTrip:
    def test_a_correct_mapper_passes(self) -> None:
        assert_mapper_round_trip(OrderMapper(), make_order(1, "ann", "a", "b"))

    def test_a_flat_mapper_passes(self) -> None:
        token = Token(
            TokenSnapshot(
                id=uuid4(), user_id=uuid4(), token="t", expires_at=datetime.now(UTC)
            )
        )

        assert_mapper_round_trip(TokenMapper(), token)

    def test_a_mapper_that_loses_data_fails(self) -> None:
        class Lossy(OrderMapper):
            def orm_to_agg(self, orm: OrderRow) -> Order:
                return Order(
                    OrderSnapshot(id=orm.id, customer=orm.customer)
                )  # drops the lines

        with pytest.raises(
            AssertionError, match="restoring an aggregate changed its snapshot"
        ):
            assert_mapper_round_trip(Lossy(), make_order(1, "ann", "a"))

    def test_an_update_that_is_not_a_no_op_fails(self) -> None:
        class Sloppy(OrderMapper):
            def update_orm_from_agg(self, orm: OrderRow, agg: Order) -> None:
                orm.lines.append(
                    LineRow(99, "ghost", 1)
                )  # duplicates data on every update

        with pytest.raises(AssertionError, match="an update with no changes altered"):
            assert_mapper_round_trip(Sloppy(), make_order(1, "ann", "a"))

    def test_the_update_step_can_be_skipped(self) -> None:
        class Sloppy(OrderMapper):
            def update_orm_from_agg(self, orm: OrderRow, agg: Order) -> None:
                orm.lines.append(LineRow(99, "ghost", 1))

        assert_mapper_round_trip(Sloppy(), make_order(), check_update=False)

    def test_an_aggregate_that_breaks_an_invariant_is_refused(self) -> None:
        with pytest.raises(InvariantViolation):
            assert_mapper_round_trip(OrderMapper(), make_order(1, ""))


class InMemoryOrders(InMemoryRepository[Order, int]):
    async def get_by_customer(self, customer: str) -> Order | None:
        for snapshot in self._stored_snapshots():
            if snapshot.customer == customer:
                return self._load(snapshot)
        return None


class TestInMemoryRepository:
    async def test_added_aggregates_are_written_on_commit_only(self) -> None:
        repo = InMemoryOrders()
        repo.add(make_order(1))

        assert repo.snapshots == {}  # nothing written yet
        repo.commit()

        assert list(repo.snapshots) == [1]

    async def test_get_by_id_returns_a_fresh_aggregate_built_from_the_snapshot(
        self,
    ) -> None:
        repo = InMemoryOrders()
        repo.seed(make_order(1, "ann", "a"))

        order = await repo.get_by_id(1)

        assert isinstance(order, Order) and order.to_snapshot().customer == "ann"
        assert await repo.get_by_id(2) is None

    async def test_the_same_object_is_returned_within_a_session(self) -> None:
        repo = InMemoryOrders()
        repo.seed(make_order(1))

        assert await repo.get_by_id(1) is await repo.get_by_id(1)

    async def test_changes_are_only_written_on_commit(self) -> None:
        repo = InMemoryOrders()
        repo.seed(make_order(1, "ann"))
        order = await repo.get_by_id(1)
        assert order is not None
        order.rename("bob")
        assert repo.snapshots[1].customer == "ann"
        repo.commit()

        assert repo.snapshots[1].customer == "bob"

    async def test_rollback_discards_changes(self) -> None:
        repo = InMemoryOrders()
        repo.seed(make_order(1, "ann"))
        order = await repo.get_by_id(1)
        assert order is not None
        order.rename("bob")
        repo.add(make_order(2))

        repo.rollback()

        assert repo.snapshots[1].customer == "ann" and 2 not in repo.snapshots
        order = await repo.get_by_id(1)
        assert order is not None
        assert order.to_snapshot().customer == "ann"

    async def test_removed_aggregates_disappear_on_commit(self) -> None:
        repo = InMemoryOrders()
        repo.seed(make_order(1))
        order = await repo.get_by_id(1)
        assert order is not None
        repo.remove(order)

        assert await repo.get_by_id(1) is None  # not resurrected inside the session
        repo.commit()

        assert repo.snapshots == {}

    async def test_removing_an_aggregate_added_in_the_session_cancels_the_insert(
        self,
    ) -> None:
        repo = InMemoryOrders()
        order = make_order(1)
        repo.add(order)
        repo.remove(order)
        repo.commit()

        assert repo.snapshots == {}

    async def test_adding_an_existing_id_is_rejected(self) -> None:
        repo = InMemoryOrders()
        repo.seed(make_order(1))

        with pytest.raises(ValueError, match="already exists"):
            repo.add(make_order(1))

    async def test_invariants_are_validated_when_writing(self) -> None:
        repo = InMemoryOrders()
        order = make_order(1, "ann")
        repo.add(order)
        order.rename("")

        with pytest.raises(InvariantViolation):
            repo.commit()
        assert repo.snapshots == {}  # nothing was written

    async def test_unchanged_aggregates_are_not_validated_or_written(self) -> None:
        repo = InMemoryOrders()
        repo._rows[1] = OrderSnapshot(
            id=1, customer=""
        )  # legacy data that breaks a rule
        await repo.get_by_id(1)

        repo.commit()  # a read-only use must not fail

        assert repo.snapshots[1].customer == ""

    async def test_custom_lookups_use_the_session(self) -> None:
        repo = InMemoryOrders()
        repo.seed(make_order(1, "ann"))

        found = await repo.get_by_customer("ann")

        assert found is await repo.get_by_id(1)
        assert await repo.get_by_customer("nobody") is None

    async def test_locking_behaves_like_a_plain_read(self) -> None:
        repo = InMemoryOrders()
        repo.seed(make_order(1))

        assert await repo.get_by_id_for_update(1, nowait=True) is await repo.get_by_id(
            1
        )

    async def test_ids_can_be_generated_for_ints_and_uuids(self) -> None:
        orders = InMemoryOrders()
        orders.seed(make_order(5))

        class Tokens(InMemoryRepository[Token]):
            pass

        assert await orders.next_id() == 6
        assert isinstance(await Tokens().next_id(), UUID)

    async def test_other_id_types_are_unsupported(self) -> None:
        class StrOrders(InMemoryRepository[Order, str]):
            pass

        with pytest.raises(UnsupportedCapabilityError):
            await StrOrders().next_id()

    def test_the_aggregate_class_must_be_known(self) -> None:
        with pytest.raises(TypeError, match="needs an aggregate class"):
            # pyrefly: ignore[direct-abstract-base-instantiation]
            InMemoryRepository()

    async def test_the_aggregate_class_can_be_passed_instead(self) -> None:

        class OrderRepo(InMemoryRepository[Order, int]):
            pass

        repo = OrderRepo(Order)
        repo.seed(make_order(1))

        assert isinstance(await repo.get_by_id(1), Order)
