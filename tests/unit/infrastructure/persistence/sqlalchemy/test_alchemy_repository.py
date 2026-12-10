from datetime import datetime
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.exc import InvalidRequestError
from sqlalchemy.orm import DeclarativeBase, joinedload

from fast_ddd.application.ports.repository import UnsupportedCapabilityError
from fast_ddd.domain.aggregate import Aggregate
from fast_ddd.domain.entity import HasId
from fast_ddd.infrastructure.persistence.sqlalchemy.alchemy_repository import (
    AlchemyRepository,
)
from fast_ddd.infrastructure.persistence.sqlalchemy.dialects import (
    DialectCapabilities,
)
from fast_ddd.infrastructure.persistence.sqlalchemy.orm import IntPrimaryKey
from fast_ddd.infrastructure.persistence.uow_identity_map import Status

from ..domain_models import (
    Candidate,
    CandidateSnapshot,
    InvariantViolation,
    Invoice,
    InvoiceSnapshot,
    LineSnapshot,
    Order,
    OrderSnapshot,
    Recruiter,
    RecruiterSnapshot,
    Token,
    TokenSnapshot,
    User,
)
from .conftest import StubUow, flush, save
from .models import (
    CandidateORM,
    InvoiceORM,
    InvoiceRepository,
    LineORM,
    OrderMapper,
    OrderORM,
    OrderRepository,
    Receipt,
    ReceiptId,
    ReceiptORM,
    ReceiptRepository,
    ReceiptSnapshot,
    RecruiterORM,
    TokenORM,
    TokenRepository,
    UserORM,
    UserRepository,
)


def make_token(token: str = "secret", user_id: UUID | None = None) -> Token:
    return Token(
        TokenSnapshot(
            id=uuid4(),
            user_id=user_id or uuid4(),
            token=token,
            expires_at=datetime(2030, 1, 1),
        )
    )


def make_order(id_: int = 1, customer: str = "ann", *skus: str) -> Order:
    lines = tuple(LineSnapshot(id=i, sku=s, quantity=1) for i, s in enumerate(skus, 1))
    return Order(OrderSnapshot(id=id_, customer=customer, lines=lines))


async def stored(open_uow, stmt):
    """Run a query in a separate unit of work, to see what is really in the database."""
    async with open_uow() as other:
        return (await other.session.execute(stmt)).all()


class TestBinding:
    def test_types_are_derived_from_the_type_arguments(self) -> None:
        assert TokenRepository.aggregate_cls is Token
        assert TokenRepository.orm_cls is TokenORM
        assert TokenRepository.id_cls is UUID  # the PEP 696 default
        assert OrderRepository.id_cls is int
        assert ReceiptRepository.id_cls is ReceiptId

    def test_a_polymorphic_base_can_be_the_aggregate(self) -> None:
        assert (
            UserRepository.aggregate_cls is User and UserRepository.orm_cls is UserORM
        )

    def test_binding_through_a_generic_intermediate(self) -> None:
        class Base[A: Aggregate, O: HasId](AlchemyRepository[A, O], abstract=True):
            pass

        class Concrete(Base[Token, TokenORM]):
            pass

        assert Concrete.aggregate_cls is Token and Concrete.orm_cls is TokenORM

    def test_the_port_can_be_mixed_in_next_to_the_adapter(self) -> None:
        from fast_ddd.application.ports.repository import Repository

        class TokenPort(Repository[Token, UUID]):
            async def get_by_token(self, token: str) -> Token | None:
                raise NotImplementedError

        class Both(TokenPort, AlchemyRepository[Token, TokenORM]):
            pass

        assert Both.aggregate_cls is Token

    def test_an_unparametrized_repository_is_rejected(self) -> None:
        with pytest.raises(TypeError, match="must bind its aggregate and ORM classes"):

            class Bad(AlchemyRepository):
                pass

    def test_open_type_variables_are_rejected_unless_abstract(self) -> None:
        with pytest.raises(TypeError, match="unresolved"):

            class Bad[O: HasId](AlchemyRepository[Token, O]):
                pass

        class Fine[O: HasId](AlchemyRepository[Token, O], abstract=True):
            pass

    def test_the_first_argument_must_be_an_aggregate(self) -> None:
        with pytest.raises(TypeError, match="must be an Aggregate class"):

            class Bad(AlchemyRepository[int, TokenORM]):  # type: ignore[type-var]
                pass

    def test_conflicting_bases_are_rejected(self) -> None:
        class One[O: HasId](AlchemyRepository[Token, O], abstract=True):
            pass

        class Two[O: HasId](AlchemyRepository[Invoice, O], abstract=True):
            pass

        with pytest.raises(TypeError, match="conflicting repository parametrizations"):

            # pyrefly: ignore[invalid-inheritance]
            class Bad(One[TokenORM], Two[TokenORM]):
                pass


class TestValidation:
    def test_a_missing_mapper_falls_back_to_the_flat_mapper(self, uow: StubUow) -> None:
        repo = TokenRepository(uow)  # no mapper_cls set

        assert type(repo._mapper._inner).__mro__[1].__name__ == "FlatAggregateMapper"

    def test_the_derived_mapper_rejects_aggregates_that_are_not_flat(
        self, uow: StubUow
    ) -> None:
        class NoMapper(AlchemyRepository[Order, OrderORM, int]):
            pass

        with pytest.raises(TypeError, match="cannot map Order"):
            NoMapper(uow)

    def test_a_model_without_a_version_column_is_refused(self, uow: StubUow) -> None:
        class Other(DeclarativeBase):
            pass

        class Plain(IntPrimaryKey, Other):
            __tablename__ = "plain"

        class Repo(AlchemyRepository[Invoice, Plain, int]):
            pass

        with pytest.raises(TypeError, match="has no version column"):
            Repo.validate()

    def test_opting_out_of_versioning_is_explicit(self) -> None:
        from sqlalchemy.orm import Mapped, mapped_column

        from fast_ddd.infrastructure.persistence.sqlalchemy.mapper import (
            FlatAggregateMapper,
        )

        class Other(DeclarativeBase):
            pass

        class Plain(IntPrimaryKey, Other):
            __tablename__ = "plain"

            number: Mapped[str] = mapped_column()

        class PlainMapper(FlatAggregateMapper[Invoice, Plain]):
            pass

        class Repo(AlchemyRepository[Invoice, Plain, int]):
            mapper_cls = PlainMapper
            versioned = False

        assert Repo._prepare().version_attr is None

    def test_opting_out_ignores_an_existing_version_column(self) -> None:
        class NoVersion(InvoiceRepository):
            versioned = False

        assert NoVersion._prepare().version_attr is None
        assert InvoiceRepository._prepare().version_attr == "version"

    def test_validation_is_cached_per_class(self) -> None:
        assert TokenRepository._prepare() is TokenRepository._prepare()


class TestQueries:
    async def test_an_aggregate_is_loaded_by_id(self, uow: StubUow, open_uow) -> None:
        token = make_token("abc")
        TokenRepository(uow).add(token)
        await save(uow)

        async with open_uow() as other:
            loaded = await TokenRepository(other).get_by_id(token.id)

        assert isinstance(loaded, Token) and loaded == token
        assert loaded.to_snapshot().token == "abc"

    async def test_a_missing_aggregate_is_none(self, uow: StubUow) -> None:
        assert await TokenRepository(uow).get_by_id(uuid4()) is None

    async def test_the_same_object_is_returned_within_a_unit_of_work(
        self, uow: StubUow
    ) -> None:
        token = make_token()
        TokenRepository(uow).add(token)
        await save(uow)
        repo = TokenRepository(uow)

        first = await repo.get_by_id(token.id)
        second = await repo.get_by_id(token.id)
        by_query = await repo.get_by_token("secret")

        assert first is second is by_query

    async def test_a_removed_aggregate_is_not_resurrected(self, uow: StubUow) -> None:
        token = make_token()
        TokenRepository(uow).add(token)
        await save(uow)
        repo = TokenRepository(uow)
        loaded = await repo.get_by_id(token.id)
        assert loaded is not None
        repo.remove(loaded)

        assert await repo.get_by_id(token.id) is None
        assert await repo.get_by_token("secret") is None  # custom queries too
        assert uow.identity_map.is_removed(repo._scope, token.id)

    async def test_equal_ids_of_different_aggregates_are_tracked_separately(
        self, uow: StubUow
    ) -> None:
        OrderRepository(uow).add(make_order(1, "ann"))
        InvoiceRepository(uow).add(Invoice(InvoiceSnapshot(id=1, number="A-1")))
        await save(uow)

        order = await OrderRepository(uow).get_by_id(1)
        invoice = await InvoiceRepository(uow).get_by_id(1)

        assert type(order) is Order and type(invoice) is Invoice
        assert len(list(uow.identity_map.values())) == 2

    async def test_eager_loading_comes_from_load_options(self, uow: StubUow) -> None:
        OrderRepository(uow).add(make_order(1, "ann", "a", "b"))
        await save(uow)

        order = await OrderRepository(uow).get_by_id(1)
        assert order is not None
        assert [l._state.sku for l in order.lines] == ["a", "b"]

    async def test_without_load_options_the_lazy_raise_relationship_is_hit(
        self, uow: StubUow
    ) -> None:
        class NoOptions(AlchemyRepository[Order, OrderORM, int]):
            mapper_cls = OrderMapper

        OrderRepository(uow).add(make_order(1, "ann", "a"))
        await save(uow)
        uow.session.expunge_all()  # forget the loaded rows so the relationship is unloaded

        with pytest.raises(InvalidRequestError, match="lazy='raise'"):
            await NoOptions(uow).get_by_id(1)

    async def test_custom_queries_built_on_select_use_the_load_options(
        self, uow: StubUow
    ) -> None:
        repo = OrderRepository(uow)
        repo.add(make_order(1, "ann", "a"))
        repo.add(make_order(2, "bob", "b"))
        repo.add(make_order(3, "ann", "c", "d"))
        await save(uow)

        orders = await OrderRepository(uow).for_customer("ann")

        assert [o.id for o in orders] == [1, 3]
        assert [len(o.lines) for o in orders] == [1, 2]

    async def test_fetch_all_removes_duplicates_from_joined_loads(
        self, uow: StubUow
    ) -> None:
        class Joined(AlchemyRepository[Order, OrderORM, int]):
            mapper_cls = OrderMapper
            load_options = (joinedload(OrderORM.lines),)

        OrderRepository(uow).add(make_order(1, "ann", "a", "b", "c"))
        await save(uow)

        orders = await Joined(uow)._fetch_all(Joined(uow)._select())

        assert len(orders) == 1 and len(orders[0].lines) == 3

    async def test_fetch_one_of_nothing_is_none(self, uow: StubUow) -> None:
        assert await TokenRepository(uow).get_by_token("nope") is None


class TestCommands:
    async def test_add_registers_and_commit_inserts(
        self, uow: StubUow, open_uow
    ) -> None:
        token = make_token()
        TokenRepository(uow).add(token)

        assert await stored(open_uow, select(TokenORM.id)) == []  # nothing written yet
        await save(uow)

        (row,) = await stored(
            open_uow, select(TokenORM.id, TokenORM.version, TokenORM.created_at)
        )
        assert row.id == token.id and row.version == 1 and row.created_at is not None

    async def test_only_changed_aggregates_are_updated(
        self, uow: StubUow, open_uow
    ) -> None:
        OrderRepository(uow).add(make_order(1, "ann"))
        await save(uow)
        repo = OrderRepository(uow)
        order = await repo.get_by_id(1)
        assert order is not None
        order.rename("bob")
        await save(uow)

        ((customer, version),) = await stored(
            open_uow, select(OrderORM.customer, OrderORM.version)
        )
        assert (customer, version) == ("bob", 2)

    async def test_an_aggregate_that_was_only_read_is_not_written(
        self, uow: StubUow, open_uow
    ) -> None:
        OrderRepository(uow).add(make_order(1, "ann", "a"))
        await save(uow)
        await OrderRepository(uow).get_by_id(1)

        await save(uow)  # nothing changed

        ((version,),) = await stored(open_uow, select(OrderORM.version))
        assert version == 1

    async def test_reading_legacy_data_that_breaks_an_invariant_does_not_fail_the_commit(
        self, uow: StubUow, open_uow
    ) -> None:
        uow.session.add(
            OrderORM(id=1, customer="", lines=[])
        )  # the rule says a customer is required
        await uow.session.commit()
        uow.session.expunge_all()

        order = await OrderRepository(uow).get_by_id(1)
        assert order is not None
        await flush(uow)  # read-only: nothing is written, so nothing is validated

        order.add_line("a")  # but a real change re-checks the rule when writing
        with pytest.raises(InvariantViolation):
            await flush(uow)

    async def test_remove_deletes_the_row_and_its_children(
        self, uow: StubUow, open_uow
    ) -> None:
        OrderRepository(uow).add(make_order(1, "ann", "a", "b"))
        await save(uow)
        repo = OrderRepository(uow)
        order = await repo.get_by_id(1)
        assert order is not None
        repo.remove(order)

        await save(uow)

        assert await stored(open_uow, select(OrderORM.id)) == []
        assert await stored(open_uow, select(LineORM.id)) == []  # ON DELETE CASCADE

    async def test_adding_then_removing_in_one_unit_writes_nothing(
        self, uow: StubUow, open_uow
    ) -> None:
        repo = TokenRepository(uow)
        token = make_token()
        repo.add(token)
        repo.remove(token)

        await save(uow)

        assert await stored(open_uow, select(TokenORM.id)) == []

    async def test_children_are_created_updated_and_removed(
        self, uow: StubUow, open_uow
    ) -> None:
        OrderRepository(uow).add(make_order(1, "ann", "a", "b"))
        await save(uow)
        order = await OrderRepository(uow).get_by_id(1)
        assert order is not None
        order.lines[0].change_quantity(5)
        order.remove_line(2)
        order.add_line("c", 3)
        await save(uow)

        rows = await stored(
            open_uow,
            select(LineORM.id, LineORM.sku, LineORM.quantity).order_by(LineORM.id),
        )
        # line 2 was removed, so the next line number is reused: 2
        assert [tuple(r) for r in rows] == [(1, "a", 5), (2, "c", 3)]


class TestPolymorphism:
    async def test_each_subclass_is_stored_and_loaded_as_itself(
        self, uow: StubUow, open_uow
    ) -> None:
        cid, rid = uuid4(), uuid4()
        users = UserRepository(uow)
        users.add(Candidate(CandidateSnapshot(id=cid, name="ann", resume_url="cv")))
        users.add(Recruiter(RecruiterSnapshot(id=rid, name="bob", company="Acme")))
        await save(uow)

        async with open_uow() as other:
            repo = UserRepository(other)
            candidate, recruiter = await repo.get_by_id(cid), await repo.get_by_id(rid)

        assert (
            type(candidate) is Candidate and candidate.to_snapshot().resume_url == "cv"
        )
        assert (
            type(recruiter) is Recruiter and recruiter.to_snapshot().company == "Acme"
        )

    async def test_one_id_is_one_object_whatever_the_subclass(
        self, uow: StubUow
    ) -> None:
        cid = uuid4()
        UserRepository(uow).add(Candidate(CandidateSnapshot(id=cid, name="ann")))
        await save(uow)
        repo = UserRepository(uow)

        assert await repo.get_by_id(cid) is await repo.get_by_id(cid)
        assert repo._scope is UserORM  # the base of the hierarchy, not CandidateORM

    async def test_updating_a_subclass_writes_both_tables_and_bumps_the_version_once(
        self, uow: StubUow, open_uow
    ) -> None:
        cid = uuid4()
        UserRepository(uow).add(
            Candidate(CandidateSnapshot(id=cid, name="ann", resume_url="cv"))
        )
        await save(uow)
        candidate = await UserRepository(uow).get_by_id(cid)
        assert candidate is not None

        candidate.rename("anna")  # base table
        candidate._state.resume_url = "cv2"  # child table
        await save(uow)

        ((name, version, resume),) = await stored(
            open_uow,
            select(CandidateORM.name, CandidateORM.version, CandidateORM.resume_url),
        )
        assert (name, version, resume) == ("anna", 2, "cv2")

    async def test_a_removed_subclass_is_deleted_from_both_tables(
        self, uow: StubUow, open_uow
    ) -> None:
        rid = uuid4()
        UserRepository(uow).add(
            Recruiter(RecruiterSnapshot(id=rid, name="bob", company="X"))
        )
        await save(uow)
        repo = UserRepository(uow)
        user = await repo.get_by_id(rid)
        assert user is not None
        repo.remove(user)

        await save(uow)

        assert await stored(open_uow, select(UserORM.id)) == []
        assert await stored(open_uow, select(RecruiterORM.id)) == []


class TestValueObjectIds:
    async def test_the_aggregate_round_trips_through_a_value_object_id(
        self, uow: StubUow, open_uow
    ) -> None:
        rid = ReceiptId(uuid4())
        ReceiptRepository(uow).add(Receipt(ReceiptSnapshot(id=rid, amount=5)))
        await save(uow)

        async with open_uow() as other:
            repo = ReceiptRepository(other)
            receipt = await repo.get_by_id(rid)
            assert receipt is not None
            receipt.change_amount(9)
            await save(other)

        async with open_uow() as other:
            receipt = await ReceiptRepository(other).get_by_id(rid)
            assert receipt is not None
            assert receipt.to_snapshot().amount == 9

    async def test_the_identity_map_works_with_value_object_ids(
        self, uow: StubUow
    ) -> None:
        rid = ReceiptId(uuid4())
        ReceiptRepository(uow).add(Receipt(ReceiptSnapshot(id=rid, amount=5)))
        await save(uow)
        repo = ReceiptRepository(uow)

        assert await repo.get_by_id(rid) is await repo.get_by_id(ReceiptId(rid.value))


class TestNextId:
    async def test_uuid_ids_are_generated(self, uow: StubUow) -> None:
        assert isinstance(await TokenRepository(uow).next_id(), UUID)

    async def test_other_id_types_need_a_sequence(self, uow: StubUow) -> None:
        with pytest.raises(UnsupportedCapabilityError, match="id_sequence"):
            await OrderRepository(uow).next_id()

    async def test_a_sequence_needs_a_database_that_has_them(
        self, uow: StubUow
    ) -> None:
        from sqlalchemy import Sequence

        class Sequenced(AlchemyRepository[Invoice, InvoiceORM, int]):
            id_sequence = Sequence("invoice_numbers")

        with pytest.raises(UnsupportedCapabilityError, match="no sequences"):
            await Sequenced(uow).next_id()

    async def test_a_sequence_value_becomes_the_id(
        self, uow: StubUow, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from sqlalchemy import Sequence

        class Sequenced(AlchemyRepository[Receipt, ReceiptORM, ReceiptId]):
            id_sequence = Sequence("receipt_numbers")

            def _id_from_sequence_value(self, value: int) -> ReceiptId:
                return ReceiptId(UUID(int=value))

        repo = Sequenced(uow)

        async def fake_scalar(_stmt):
            return 42

        monkeypatch.setitem(
            __import__(
                "fast_ddd.infrastructure.persistence.sqlalchemy.dialects",
                fromlist=["x"],
            )._REGISTRY,
            "sqlite",
            DialectCapabilities(sequences=True),
        )
        monkeypatch.setattr(uow.session, "scalar", fake_scalar)

        assert await repo.next_id() == ReceiptId(UUID(int=42))


class TestBulkStatements:
    async def test_bulk_delete_returns_the_ids_and_evicts_tracked_aggregates(
        self, uow: StubUow, open_uow
    ) -> None:
        user_id = uuid4()
        keep, drop = make_token("keep"), make_token("drop", user_id)
        repo = TokenRepository(uow)
        repo.add(keep)
        repo.add(drop)
        await save(uow)
        repo = TokenRepository(uow)
        tracked = await repo.get_by_id(drop.id)
        assert tracked is not None
        await repo.get_by_id(keep.id)

        deleted = await repo.delete_all_for_user(user_id)

        assert deleted == [drop.id]
        assert uow.identity_map.get_clean(repo._scope, drop.id) is None  # evicted
        assert uow.identity_map.get_clean(repo._scope, keep.id) is not None
        tracked.rotate("later")  # a stale aggregate must not be written back
        await save(uow)
        ids = [r.id for r in await stored(open_uow, select(TokenORM.id))]
        assert ids == [keep.id]

    async def test_bulk_delete_also_evicts_aggregates_removed_in_the_same_unit(
        self, uow: StubUow
    ) -> None:
        user_id = uuid4()
        token = make_token("t", user_id)
        TokenRepository(uow).add(token)
        await save(uow)
        repo = TokenRepository(uow)
        stored = await repo.get_by_id(token.id)
        assert stored is not None
        repo.remove(stored)

        await repo.delete_all_for_user(user_id)

        await save(uow)  # no second DELETE of an already deleted row
        assert list(uow.identity_map.values()) == []

    async def test_bulk_delete_without_returning_selects_the_ids_first(
        self, uow: StubUow, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        user_id = uuid4()
        token = make_token("t", user_id)
        TokenRepository(uow).add(token)
        await save(uow)
        monkeypatch.setattr(uow.session.get_bind().dialect, "delete_returning", False)

        deleted = await TokenRepository(uow).delete_all_for_user(user_id)

        assert deleted == [token.id]

    async def test_bulk_delete_of_nothing_returns_nothing(self, uow: StubUow) -> None:
        assert await TokenRepository(uow).delete_all_for_user(uuid4()) == []

    async def test_conflict_safe_insert_skips_existing_rows(
        self, uow: StubUow, open_uow
    ) -> None:
        existing = make_token("dup")
        TokenRepository(uow).add(existing)
        await save(uow)
        fresh, duplicate = make_token("fresh"), make_token("dup")
        repo = TokenRepository(uow)

        inserted = await repo.insert_new([fresh, duplicate])
        await uow.session.commit()

        assert inserted == [fresh.id]
        tokens = sorted(r.token for r in await stored(open_uow, select(TokenORM.token)))
        assert tokens == ["dup", "fresh"]

    async def test_bulk_inserted_rows_get_the_database_defaults(
        self, uow: StubUow, open_uow
    ) -> None:
        token = make_token("fresh")

        await TokenRepository(uow).insert_new([token])
        await uow.session.commit()

        ((version, created),) = await stored(
            open_uow, select(TokenORM.version, TokenORM.created_at)
        )
        assert version == 1 and created is not None

    async def test_inserted_aggregates_are_tracked_so_their_events_are_published(
        self, uow: StubUow
    ) -> None:
        fresh, duplicate = make_token("fresh"), make_token("dup")
        TokenRepository(uow).add(duplicate)
        await save(uow)
        fresh.rotate("fresh2")
        repo = TokenRepository(uow)

        await repo.insert_new([fresh, make_token("dup")])

        entry = uow.identity_map.get_entry(repo._scope, fresh.id)
        assert entry is not None
        assert entry.status is Status.INSERTED_FOR_EVENTS_ONLY
        assert len(uow.identity_map.pull_domain_events()) == 1
        assert (
            len(list(uow.identity_map.values())) == 1
        )  # the skipped duplicate is not tracked

    async def test_inserting_nothing_does_nothing(self, uow: StubUow) -> None:
        assert await TokenRepository(uow).insert_new([]) == []

    async def test_a_database_without_conflict_safe_insert_is_unsupported(
        self, uow: StubUow, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from fast_ddd.infrastructure.persistence.sqlalchemy import dialects

        monkeypatch.setitem(dialects._REGISTRY, "sqlite", DialectCapabilities())

        with pytest.raises(
            UnsupportedCapabilityError, match="conflict-safe bulk insert"
        ):
            await TokenRepository(uow).insert_new([make_token()])


class TestRowLocksOnSqlite:
    async def test_locking_is_unsupported_where_the_database_has_no_row_locks(
        self, uow: StubUow
    ) -> None:
        with pytest.raises(
            UnsupportedCapabilityError, match="sqlite does not support row locks"
        ):
            await TokenRepository(uow).get_by_id_for_update(uuid4())

    async def test_the_default_port_behavior_is_inherited_for_unknown_adapters(
        self,
    ) -> None:
        from fast_ddd.application.ports.repository import Repository

        assert (
            Repository.get_by_id_for_update
            is not AlchemyRepository.get_by_id_for_update
        )
