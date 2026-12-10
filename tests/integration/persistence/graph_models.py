"""A schema where aggregates reference each other ONLY by foreign-key column.

There is deliberately no `relationship()` anywhere: this is the pattern the
library recommends ("aggregates reference each other by id"), and the one
SQLAlchemy does not order a flush for. Every aggregate has the same shape
(`id`, `ref`, `name`), so one state/snapshot pair serves them all.

* `Parent` <- `Child`: a plain parent/child foreign key.
* `Left`, `Right`: two tables with no foreign key at all (for explicit ordering).
* `Alpha` <-> `Beta`: a foreign-key cycle made safe by DEFERRABLE constraints.
* `Hard1` <-> `Hard2`: a cycle with immediate constraints (cannot be flushed).
* `Cat`: a table that references itself.
"""

from dataclasses import dataclass
from functools import cached_property

from sqlalchemy import ForeignKey, MetaData, String
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from fast_ddd.domain.aggregate import Aggregate
from fast_ddd.domain.flavors.dataclass_models import DataclassSnapshot, DataclassState
from fast_ddd.infrastructure.persistence.sqlalchemy.alchemy_repository import (
    AlchemyRepository,
)
from fast_ddd.infrastructure.persistence.sqlalchemy.alchemy_uow import AlchemyUnitOfWork
from fast_ddd.infrastructure.persistence.sqlalchemy.mapper import FlatAggregateMapper
from fast_ddd.infrastructure.persistence.sqlalchemy.orm import (
    NAMING_CONVENTION,
    IntPrimaryKey,
    VersionedMixin,
)


@dataclass(kw_only=True)
class NodeState(DataclassState[int]):
    ref: int | None = None
    name: str = ""


@dataclass(frozen=True, kw_only=True)
class NodeSnapshot(DataclassSnapshot[int]):
    ref: int | None = None
    name: str = ""


class Node(Aggregate[int, NodeSnapshot, NodeState], abstract=True):
    """Shared behavior of every aggregate in this schema."""

    @classmethod
    def create(cls, id_: int, ref: int | None = None, name: str = "") -> "Node":
        return cls(NodeSnapshot(id=id_, ref=ref, name=name))

    def point_to(self, ref: int | None) -> None:
        self._state.ref = ref

    def rename(self, name: str) -> None:
        self._state.name = name


class Parent(Node): ...


class Child(Node): ...


class Left(Node): ...


class Right(Node): ...


class Alpha(Node): ...


class Beta(Node): ...


class Hard1(Node): ...


class Hard2(Node): ...


class Cat(Node): ...


class GraphBase(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class ParentORM(IntPrimaryKey, VersionedMixin, GraphBase):
    __tablename__ = "parents"
    ref: Mapped[int | None] = mapped_column(default=None)
    name: Mapped[str] = mapped_column(String(20), default="")


class ChildORM(IntPrimaryKey, VersionedMixin, GraphBase):
    __tablename__ = "children"
    ref: Mapped[int | None] = mapped_column(ForeignKey("parents.id"), default=None)
    name: Mapped[str] = mapped_column(String(20), default="")


class LeftORM(IntPrimaryKey, VersionedMixin, GraphBase):
    __tablename__ = "lefts"
    ref: Mapped[int | None] = mapped_column(default=None)
    name: Mapped[str] = mapped_column(String(20), default="")


class RightORM(IntPrimaryKey, VersionedMixin, GraphBase):
    __tablename__ = "rights"
    ref: Mapped[int | None] = mapped_column(default=None)
    name: Mapped[str] = mapped_column(String(20), default="")


class AlphaORM(IntPrimaryKey, VersionedMixin, GraphBase):
    __tablename__ = "alphas"
    ref: Mapped[int | None] = mapped_column(
        ForeignKey("betas.id", deferrable=True, initially="DEFERRED", use_alter=True),
        default=None,
    )
    name: Mapped[str] = mapped_column(String(20), default="")


class BetaORM(IntPrimaryKey, VersionedMixin, GraphBase):
    __tablename__ = "betas"
    ref: Mapped[int | None] = mapped_column(
        ForeignKey("alphas.id", deferrable=True, initially="DEFERRED"), default=None
    )
    name: Mapped[str] = mapped_column(String(20), default="")


class Hard1ORM(IntPrimaryKey, VersionedMixin, GraphBase):
    __tablename__ = "hard1s"
    ref: Mapped[int | None] = mapped_column(
        ForeignKey("hard2s.id", use_alter=True), default=None
    )
    name: Mapped[str] = mapped_column(String(20), default="")


class Hard2ORM(IntPrimaryKey, VersionedMixin, GraphBase):
    __tablename__ = "hard2s"
    ref: Mapped[int | None] = mapped_column(ForeignKey("hard1s.id"), default=None)
    name: Mapped[str] = mapped_column(String(20), default="")


class CatORM(IntPrimaryKey, VersionedMixin, GraphBase):
    __tablename__ = "cats"
    ref: Mapped[int | None] = mapped_column(ForeignKey("cats.id"), default=None)
    name: Mapped[str] = mapped_column(String(20), default="")


class ParentMapper(FlatAggregateMapper[Parent, ParentORM]): ...


class ChildMapper(FlatAggregateMapper[Child, ChildORM]): ...


class LeftMapper(FlatAggregateMapper[Left, LeftORM]): ...


class RightMapper(FlatAggregateMapper[Right, RightORM]): ...


class AlphaMapper(FlatAggregateMapper[Alpha, AlphaORM]): ...


class BetaMapper(FlatAggregateMapper[Beta, BetaORM]): ...


class Hard1Mapper(FlatAggregateMapper[Hard1, Hard1ORM]): ...


class Hard2Mapper(FlatAggregateMapper[Hard2, Hard2ORM]): ...


class CatMapper(FlatAggregateMapper[Cat, CatORM]): ...


class ParentRepository(AlchemyRepository[Parent, ParentORM, int]): ...


class ChildRepository(AlchemyRepository[Child, ChildORM, int]): ...


class LeftRepository(AlchemyRepository[Left, LeftORM, int]): ...


class RightRepository(AlchemyRepository[Right, RightORM, int]): ...


class AlphaRepository(AlchemyRepository[Alpha, AlphaORM, int]): ...


class BetaRepository(AlchemyRepository[Beta, BetaORM, int]): ...


class Hard1Repository(AlchemyRepository[Hard1, Hard1ORM, int]): ...


class Hard2Repository(AlchemyRepository[Hard2, Hard2ORM, int]): ...


class CatRepository(AlchemyRepository[Cat, CatORM, int]): ...


class GraphUow(AlchemyUnitOfWork):
    """Unit of work over the graph schema. Repositories are created lazily, inside the block."""

    @cached_property
    def parents(self) -> ParentRepository:
        return ParentRepository(self)

    @cached_property
    def children(self) -> ChildRepository:
        return ChildRepository(self)

    @cached_property
    def lefts(self) -> LeftRepository:
        return LeftRepository(self)

    @cached_property
    def rights(self) -> RightRepository:
        return RightRepository(self)

    @cached_property
    def alphas(self) -> AlphaRepository:
        return AlphaRepository(self)

    @cached_property
    def betas(self) -> BetaRepository:
        return BetaRepository(self)

    @cached_property
    def hard1s(self) -> Hard1Repository:
        return Hard1Repository(self)

    @cached_property
    def hard2s(self) -> Hard2Repository:
        return Hard2Repository(self)

    @cached_property
    def cats(self) -> CatRepository:
        return CatRepository(self)
