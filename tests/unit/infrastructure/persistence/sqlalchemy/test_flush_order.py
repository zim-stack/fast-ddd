"""Dependency ordering of tables and stored objects (no database needed)."""

from sqlalchemy import Column, ForeignKey, Integer, MetaData, String, Table
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from fast_ddd.infrastructure.persistence.sqlalchemy.flush_order import (
    FlushOrder,
    table_groups,
)


class Base(DeclarativeBase):
    pass


def pk() -> Mapped[int]:
    return mapped_column(primary_key=True, autoincrement=False)


class Root(Base):
    __tablename__ = "root"
    id: Mapped[int] = pk()


class Mid(Base):
    __tablename__ = "mid"
    id: Mapped[int] = pk()
    root_id: Mapped[int] = mapped_column(ForeignKey("root.id"))


class Leaf(Base):
    __tablename__ = "leaf"
    id: Mapped[int] = pk()
    mid_id: Mapped[int] = mapped_column(ForeignKey("mid.id"))


class Solo(Base):
    __tablename__ = "solo"
    id: Mapped[int] = pk()


class Left(Base):  # Left and Right reference each other: a foreign-key cycle
    __tablename__ = "left_side"
    id: Mapped[int] = pk()
    right_id: Mapped[int | None] = mapped_column(
        ForeignKey("right_side.id", use_alter=True)
    )


class Right(Base):
    __tablename__ = "right_side"
    id: Mapped[int] = pk()
    left_id: Mapped[int | None] = mapped_column(ForeignKey("left_side.id"))


class AfterCycle(Base):  # depends on the cyclic group
    __tablename__ = "after_cycle"
    id: Mapped[int] = pk()
    left_id: Mapped[int] = mapped_column(ForeignKey("left_side.id"))


class Tree(Base):  # references itself
    __tablename__ = "tree"
    id: Mapped[int] = pk()
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("tree.id"))


class Vehicle(Base):  # joined table inheritance
    __tablename__ = "vehicle"
    id: Mapped[int] = pk()
    kind: Mapped[str] = mapped_column(String(10))
    __mapper_args__ = {"polymorphic_on": "kind", "polymorphic_identity": "vehicle"}


class Car(Vehicle):
    __tablename__ = "car"
    id: Mapped[int] = mapped_column(ForeignKey("vehicle.id"), primary_key=True)
    __mapper_args__ = {"polymorphic_identity": "car"}


class Garage(Base):
    __tablename__ = "garage"
    id: Mapped[int] = pk()
    car_id: Mapped[int] = mapped_column(ForeignKey("car.id"))


def group(name: str) -> int:
    return table_groups(Base.metadata)[Base.metadata.tables[name]]


class TestTableGroups:
    def test_a_table_comes_after_the_tables_it_references(self) -> None:
        assert group("root") < group("mid") < group("leaf")

    def test_every_table_has_a_group(self) -> None:
        assert set(table_groups(Base.metadata)) == set(Base.metadata.tables.values())

    def test_tables_in_a_foreign_key_cycle_share_a_group(self) -> None:
        assert group("left_side") == group("right_side")

    def test_a_table_depending_on_a_cycle_comes_after_all_of_it(self) -> None:
        assert group("after_cycle") > group("left_side")

    def test_a_self_referencing_table_is_not_a_cycle_with_others(self) -> None:
        assert group("tree") not in {group("left_side"), group("root")}

    def test_a_table_inheritance_leaf_comes_after_its_base(self) -> None:
        assert group("vehicle") < group("car") < group("garage")

    def test_unrelated_tables_get_their_own_groups(self) -> None:
        assert group("solo") != group("root")

    def test_the_result_is_deterministic(self) -> None:
        first = dict(table_groups(Base.metadata))
        _GROUP_CACHE_CLEAR()

        assert dict(table_groups(Base.metadata)) == first

    def test_the_result_is_cached_per_metadata(self) -> None:
        assert table_groups(Base.metadata) is table_groups(Base.metadata)

    def test_tables_added_later_are_picked_up(self) -> None:
        metadata = MetaData()
        Table("a", metadata, Column("id", Integer, primary_key=True))
        before = table_groups(metadata)

        Table(
            "b",
            metadata,
            Column("id", Integer, primary_key=True),
            Column("a_id", ForeignKey("a.id")),
        )
        after = table_groups(metadata)

        assert len(before) == 1 and len(after) == 2
        assert after[metadata.tables["a"]] < after[metadata.tables["b"]]

    def test_a_long_chain_is_ordered_end_to_end(self) -> None:
        metadata = MetaData()
        previous = None
        names = [f"t{i:03d}" for i in range(60)]
        for name in names:
            columns = [Column("id", Integer, primary_key=True)]
            if previous is not None:
                columns.append(Column("prev_id", ForeignKey(f"{previous}.id")))
            Table(name, metadata, *columns)
            previous = name

        groups = table_groups(metadata)

        assert [groups[metadata.tables[n]] for n in names] == sorted(groups.values())
        assert len(set(groups.values())) == 60


def _GROUP_CACHE_CLEAR() -> None:
    from fast_ddd.infrastructure.persistence.sqlalchemy import flush_order

    flush_order._GROUP_CACHE.clear()


class TestFlushOrderKeys:
    def test_a_child_sorts_after_its_parent(self) -> None:
        order = FlushOrder()

        assert (
            order.key(Root(id=1))
            < order.key(Mid(id=1, root_id=1))
            < order.key(Leaf(id=1, mid_id=1))
        )

    def test_table_inheritance_uses_the_most_dependent_table(self) -> None:
        order = FlushOrder()

        assert (
            order.key(Vehicle(id=1))
            < order.key(Car(id=1))
            < order.key(Garage(id=1, car_id=1))
        )

    def test_objects_of_one_table_share_a_key(self) -> None:
        order = FlushOrder()

        assert order.key(Root(id=1)) == order.key(Root(id=2))


class TestGroups:
    def test_parents_come_first(self) -> None:
        items = [Leaf(id=1, mid_id=1), Root(id=1), Mid(id=1, root_id=1)]

        result = FlushOrder().groups(items, lambda o: o)

        assert [type(g[0]) for g in result] == [Root, Mid, Leaf]

    def test_deletes_run_in_reverse(self) -> None:
        items = [Root(id=1), Mid(id=1, root_id=1), Leaf(id=1, mid_id=1)]

        result = FlushOrder().groups(items, lambda o: o, reverse=True)

        assert [type(g[0]) for g in result] == [Leaf, Mid, Root]

    def test_items_of_one_group_keep_their_registration_order(self) -> None:
        items = [Root(id=3), Root(id=1), Root(id=2)]

        (only,) = FlushOrder().groups(items, lambda o: o)

        assert [r.id for r in only] == [3, 1, 2]

    def test_cyclic_tables_land_in_one_group(self) -> None:
        items = [Left(id=1, right_id=1), Right(id=1, left_id=1)]

        result = FlushOrder().groups(items, lambda o: o)

        assert len(result) == 1 and len(result[0]) == 2

    def test_one_group_per_table_otherwise(self) -> None:
        items = [Root(id=1), Root(id=2), Mid(id=1, root_id=1)]

        result = FlushOrder().groups(items, lambda o: o)

        assert [len(g) for g in result] == [2, 1]

    def test_nothing_in_nothing_out(self) -> None:
        assert FlushOrder().groups([], lambda o: o) == []

    def test_items_are_flushed_through_the_object_the_callback_returns(self) -> None:
        items = [("child", Mid(id=1, root_id=1)), ("parent", Root(id=1))]

        result = FlushOrder().groups(items, lambda item: item[1])

        assert [g[0][0] for g in result] == ["parent", "child"]


class TestExplicitOrder:
    def test_listed_classes_go_first_in_the_given_order(self) -> None:
        # The schema says Root before Mid; the explicit list overrides it.
        order = FlushOrder([Mid, Root])
        items = [Root(id=1), Mid(id=1, root_id=1)]

        result = order.groups(items, lambda o: o)

        assert [type(g[0]) for g in result] == [Mid, Root]

    def test_unlisted_classes_follow_in_dependency_order(self) -> None:
        order = FlushOrder([Solo])
        items = [Leaf(id=1, mid_id=1), Root(id=1), Solo(id=1)]

        result = order.groups(items, lambda o: o)

        assert [type(g[0]) for g in result] == [Solo, Root, Leaf]

    def test_deletes_reverse_the_explicit_order_too(self) -> None:
        order = FlushOrder([Mid, Root])
        items = [Root(id=1), Mid(id=1, root_id=1)]

        result = order.groups(items, lambda o: o, reverse=True)

        assert [type(g[0]) for g in result] == [Root, Mid]

    def test_a_listed_base_class_matches_its_subclasses(self) -> None:
        order = FlushOrder([Vehicle])

        assert order.key(Car(id=1)) == (0, 0)

    def test_an_empty_list_means_pure_dependency_order(self) -> None:
        assert FlushOrder([]).key(Root(id=1))[0] == 1
