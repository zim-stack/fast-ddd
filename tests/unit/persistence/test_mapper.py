from uuid import uuid4

import pytest

from fast_ddd.domain.aggregate import Aggregate
from fast_ddd.domain.entity import HasId
from fast_ddd.infrastructure.persistence.mapper import (
    AggregateMapper,
    PolymorphicMapper,
)

from .domain_models import (
    Candidate,
    CandidateSnapshot,
    Invoice,
    Order,
    Recruiter,
    RecruiterSnapshot,
    User,
)
from .fakes import (
    CandidateMapper,
    CandidateRow,
    InvoiceMapper,
    InvoiceRow,
    OrderMapper,
    RecruiterRow,
    UserMapper,
    UserRow,
)


class TestBinding:
    def test_classes_are_derived_from_the_type_arguments(self) -> None:
        assert OrderMapper.aggregate_cls is Order
        assert OrderMapper.orm_cls.__name__ == "OrderRow"

    def test_identity_scope_defaults_to_the_orm_class(self) -> None:
        assert OrderMapper().identity_scope is OrderMapper.orm_cls

    def test_binding_through_a_generic_intermediate(self) -> None:
        class Base[A: Aggregate, O: HasId](AggregateMapper[A, O], abstract=True):
            def orm_to_agg(self, orm) -> A:
                raise NotImplementedError

            def agg_to_orm(self, agg) -> O:
                raise NotImplementedError

            def update_orm_from_agg(self, orm: O, agg: A) -> None:
                raise NotImplementedError

        class Concrete(Base[Invoice, InvoiceRow]):
            pass

        assert Concrete.aggregate_cls is Invoice and Concrete.orm_cls is InvoiceRow

    def test_a_subclass_inherits_the_binding(self) -> None:
        class Sub(OrderMapper):
            pass

        assert Sub.aggregate_cls is Order

    def test_an_unparametrized_mapper_is_rejected(self) -> None:
        with pytest.raises(TypeError, match="must bind its aggregate and ORM classes"):

            class Bad(AggregateMapper):
                pass

    def test_open_type_variables_are_rejected_unless_abstract(self) -> None:
        with pytest.raises(TypeError, match="unresolved"):

            class Bad[O: HasId](AggregateMapper[Order, O]):
                pass

        class Fine[O: HasId](AggregateMapper[Order, O], abstract=True):
            pass

    def test_the_first_argument_must_be_an_aggregate(self) -> None:
        with pytest.raises(TypeError, match="must be an Aggregate class"):

            class Bad(AggregateMapper[int, InvoiceRow]):  # type: ignore[type-var]
                pass

    def test_conflicting_bases_are_rejected(self) -> None:
        class One[O: HasId](AggregateMapper[Order, O], abstract=True):
            pass

        class Two[O: HasId](AggregateMapper[Invoice, O], abstract=True):
            pass

        with pytest.raises(TypeError, match="conflicting mapper parametrizations"):

            # pyrefly: ignore[invalid-inheritance]
            class Bad(One[InvoiceRow], Two[InvoiceRow]):
                pass


class TestPolymorphicMapper:
    def test_loading_dispatches_on_the_stored_class(self) -> None:
        mapper = UserMapper()
        uid = uuid4()

        candidate = mapper.orm_to_agg(CandidateRow(uid, "ann", "cv"))
        recruiter = mapper.orm_to_agg(RecruiterRow(uid, "bob", "Acme"))

        assert (
            type(candidate) is Candidate and candidate.to_snapshot().resume_url == "cv"
        )
        assert (
            type(recruiter) is Recruiter and recruiter.to_snapshot().company == "Acme"
        )

    def test_saving_dispatches_on_the_aggregate_class(self) -> None:
        mapper = UserMapper()

        row = mapper.agg_to_orm(
            Recruiter(RecruiterSnapshot(id=uuid4(), name="bob", company="Acme"))
        )

        assert type(row) is RecruiterRow and row.company == "Acme"

    def test_updating_uses_the_matching_mapper(self) -> None:
        mapper = UserMapper()
        candidate = Candidate(CandidateSnapshot(id=uuid4(), name="ann"))
        row = CandidateRow(candidate.id, "ann")
        candidate.rename("anna")

        mapper.update_orm_from_agg(row, candidate)

        assert row.name == "anna"

    def test_updating_with_a_mismatched_stored_class_is_rejected(self) -> None:
        mapper = UserMapper()
        candidate = Candidate(CandidateSnapshot(id=uuid4(), name="ann"))

        with pytest.raises(TypeError, match="Invalid orm class"):
            mapper.update_orm_from_agg(RecruiterRow(candidate.id, "ann"), candidate)

    def test_unknown_classes_are_rejected(self) -> None:
        mapper = UserMapper()

        with pytest.raises(TypeError, match="Unsupported subclass of UserRow"):
            mapper.orm_to_agg(UserRow(uuid4(), "x"))  # type: ignore[arg-type]
        with pytest.raises(TypeError, match="Unsupported subclass of User"):
            mapper.agg_to_orm(Order.__new__(Order))  # type: ignore[arg-type]

    def test_a_subclass_of_a_mapped_aggregate_uses_its_parents_mapper(self) -> None:
        class Senior(Candidate):
            pass

        senior = Senior(CandidateSnapshot(id=uuid4(), name="ann"))

        assert type(UserMapper().agg_to_orm(senior)) is CandidateRow

    def test_the_polymorphic_mapper_is_bound_like_any_other(self) -> None:
        assert UserMapper.aggregate_cls is User and UserMapper.orm_cls is UserRow

    def test_mappers_must_be_listed(self) -> None:
        with pytest.raises(TypeError, match="must list its concrete mappers"):

            class Bad(PolymorphicMapper[User, UserRow]):
                pass

    def test_listed_mappers_must_belong_to_the_hierarchy(self) -> None:
        with pytest.raises(TypeError, match="which is not a User"):

            class Bad(PolymorphicMapper[User, UserRow]):
                mappers = (InvoiceMapper,)

    def test_listed_mappers_must_not_overlap(self) -> None:
        with pytest.raises(TypeError, match="two mappers handle"):

            class Bad(PolymorphicMapper[User, UserRow]):
                mappers = (CandidateMapper, CandidateMapper)

    def test_listed_mappers_must_be_bound(self) -> None:
        with pytest.raises(TypeError, match="is not a bound AggregateMapper"):

            class Bad(PolymorphicMapper[User, UserRow]):
                mappers = (object,)  # type: ignore[assignment]
