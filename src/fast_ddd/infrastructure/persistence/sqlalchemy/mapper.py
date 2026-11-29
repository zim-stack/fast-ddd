"""SQLAlchemy mappers.

* `FlatAggregateMapper`: an optional convenience for the simplest aggregates.
  Plug it in instead of writing the mapping by hand.
* `AlchemyMapperAdapter`: adapts any mapper (hand-written or flat) to
  SQLAlchemy, adding the identity scope and an optimistic-lock version bump that
  covers the whole aggregate. Repositories apply it automatically.
"""

import types
import typing
from collections.abc import Mapping, Sequence
from collections.abc import Set as AbstractSet
from typing import Any, ClassVar, NamedTuple

from sqlalchemy import inspect as sa_inspect
from sqlalchemy.orm import Mapper
from sqlalchemy.types import TypeDecorator

from fast_ddd.domain.aggregate import Aggregate
from fast_ddd.domain.entity import HasId
from fast_ddd.domain.models import FieldInfo, adapter_for
from fast_ddd.infrastructure.persistence.mapper import AggregateMapper


class _FieldPlan(NamedTuple):
    name: str  # snapshot field / attribute name on the aggregate's snapshot
    init_name: str  # snapshot __init__ keyword
    init: bool
    target: str  # attribute name on the stored object


class _ModelInfo(NamedTuple):
    columns: dict[str, Any]  # attribute name -> mapped column property
    relationships: set[str]
    composites: set[str]
    exempt: set[str | None]  # version and discriminator: never need a snapshot field


def _unwrap(annotation: Any) -> Any:
    """Strip `Annotated[...]` and `X | None` down to the underlying annotation."""
    while True:
        origin = typing.get_origin(annotation)
        if origin is typing.Annotated:
            annotation = typing.get_args(annotation)[0]
        elif origin in (typing.Union, types.UnionType):
            args = [a for a in typing.get_args(annotation) if a is not type(None)]
            if len(args) != 1:
                return annotation
            annotation = args[0]
        else:
            return annotation


def _needs_codec(annotation: Any) -> bool:
    """True for annotations a plain column cannot hold: containers and models."""
    annotation = _unwrap(annotation)
    origin = typing.get_origin(annotation) or annotation
    if origin in (tuple, list, set, frozenset, dict, Mapping, Sequence, AbstractSet):
        return True
    return isinstance(origin, type) and adapter_for(origin) is not None


def _has_default(column: Any) -> bool:
    return bool(
        column.nullable
        or column.default is not None
        or column.server_default is not None
    )


class FlatAggregateMapper[A: Aggregate, O: HasId](AggregateMapper[A, O], abstract=True):
    """Maps an aggregate to ONE stored object field by field. Secondary and optional.

    Use it for trivial aggregates: no inner entities, snapshot fields that
    correspond one-to-one to columns of a single mapped class. Plug it in
    instead of writing a mapper:

        class TokenMapper(FlatAggregateMapper[Token, TokenORM]):
            pass

    Aggregates with inner entities, relationships, or values spread over several
    columns are NOT its job. Write an `AggregateMapper` by hand; this class
    rejects them with a message saying so instead of guessing.

    Rules, checked when the mapper is first used (see `validate`):

    * every snapshot field has a column of the same name on the stored class,
      or an entry in `field_map` (snapshot field name -> attribute name);
    * a field that holds a container or a value object needs a column whose
      type converts it (a `TypeDecorator`, such as `value_object_type`);
    * relationships and composite attributes are rejected;
    * stored columns without a snapshot field must be nullable or have a default
      (the optimistic-lock version and the polymorphic discriminator are exempt).

    It never touches the version column: `AlchemyMapperAdapter` does.
    """

    # Snapshot field name -> attribute name on the stored class, for renames.
    field_map: ClassVar[Mapping[str, str]] = {}

    _validated_plan: ClassVar[tuple[_FieldPlan, ...] | None] = None

    def __init__(self) -> None:
        self._plan = type(self)._plan_for()

    @classmethod
    def validate(cls) -> None:
        """Check the mapping against the SQLAlchemy model.

        This runs automatically the first time the mapper is used, and the
        result is cached. Call it yourself at start-up or in a test to fail
        early. It does not run when the class is defined, because SQLAlchemy
        configures all models together and that fails until every model has
        been imported.

        Raises:
            TypeError: If the aggregate does not fit a flat mapping. The message
                lists every problem found.
        """
        cls._plan_for()

    def orm_to_agg(self, orm: O) -> A:
        snapshot_cls = self.aggregate_cls._snapshot_cls
        data = {p.init_name: getattr(orm, p.target) for p in self._plan if p.init}
        return self.aggregate_cls(snapshot_cls(**data))

    def agg_to_orm(self, agg: A) -> O:
        snapshot = agg.to_snapshot()  # validates invariants before anything is written
        return self.orm_cls(**{p.target: getattr(snapshot, p.name) for p in self._plan})

    def update_orm_from_agg(self, orm: O, agg: A) -> None:
        snapshot = agg.to_snapshot()
        for p in self._plan:
            if p.name == "id":
                continue  # the id never changes
            value = getattr(snapshot, p.name)
            if getattr(orm, p.target) != value:  # assign only real changes
                setattr(orm, p.target, value)

    @classmethod
    def _plan_for(cls) -> tuple[_FieldPlan, ...]:
        """The validated, cached field plan."""
        cached = cls.__dict__.get("_validated_plan")
        if cached is not None:
            return cached
        plan = _FieldPlanBuilder(cls).build()
        cls._validated_plan = plan
        return plan


class _FieldPlanBuilder:
    """Checks one flat aggregate mapper against its SQLAlchemy model and builds the field plan."""

    def __init__(self, mapper: type[FlatAggregateMapper]) -> None:
        self._mapper = mapper
        self._snapshot_cls = mapper.aggregate_cls._snapshot_cls
        snapshot_adapter = adapter_for(self._snapshot_cls)
        assert snapshot_adapter is not None  # guaranteed by the aggregate's own checks
        self._fields = snapshot_adapter.fields(self._snapshot_cls)
        self._model = self._inspect_model()

    def build(self) -> tuple[_FieldPlan, ...]:
        """Validate every field mapping and return the plan, or raise TypeError listing all problems."""
        targets = {
            f.name: self._mapper.field_map.get(f.name, f.name) for f in self._fields
        }

        problems = self._field_map_problems()
        for f in self._fields:
            if (problem := self._field_problem(f, targets[f.name])) is not None:
                problems.append(problem)
        problems += self._unmapped_column_problems(set(targets.values()))

        if problems:
            raise TypeError(self._error_message(problems))

        return tuple(
            _FieldPlan(f.name, f.init_name, f.init, targets[f.name])
            for f in self._fields
        )

    def _inspect_model(self) -> _ModelInfo:
        """Read what the SQLAlchemy model offers: columns, relationships, exemptions."""
        sa_mapper: Mapper[Any] = sa_inspect(self._mapper.orm_cls)
        return _ModelInfo(
            columns={a.key: a for a in sa_mapper.column_attrs},
            relationships=set(sa_mapper.relationships.keys()),
            composites=set(sa_mapper.composites.keys()),
            exempt={_version_key(sa_mapper), _discriminator_key(sa_mapper)},
        )

    def _field_map_problems(self) -> list[str]:
        """`field_map` entries that name something that is not a snapshot field."""
        snapshot_field_names = {f.name for f in self._fields}
        return [
            f"field_map names '{source}', which is not a snapshot field"
            for source in self._mapper.field_map
            if source not in snapshot_field_names
        ]

    def _field_problem(self, field: FieldInfo, target: str) -> str | None:
        """Why one snapshot field cannot be copied into `target`, or `None` if it can."""
        if target in self._model.relationships or target in self._model.composites:
            return (
                f"'{field.name}' maps to a relationship or composite; "
                "flat mapping handles plain columns only"
            )
        if target not in self._model.columns:
            return (
                f"snapshot field '{field.name}' has no column '{target}' on "
                f"{self._mapper.orm_cls.__name__} (add it, or use field_map)"
            )
        column_type = self._model.columns[target].columns[0].type
        if _needs_codec(field.annotation) and not isinstance(
            column_type, TypeDecorator
        ):
            return (
                f"'{field.name}' holds a container or a value object, so column "
                f"'{target}' needs a TypeDecorator that converts it"
            )
        return None

    def _unmapped_column_problems(self, used: set[str]) -> list[str]:
        """Stored columns with no snapshot field that an insert could not fill."""
        return [
            f"column '{key}' has no snapshot field, is not nullable and has no "
            "default, so inserts would fail"
            for key, attr in self._model.columns.items()
            if key not in used
            and key not in self._model.exempt
            and not _has_default(attr.columns[0])
        ]

    def _error_message(self, problems: list[str]) -> str:
        listing = "\n  - ".join(problems)
        return (
            f"{self._mapper.__qualname__} cannot map {self._mapper.aggregate_cls.__qualname__} "
            f"to {self._mapper.orm_cls.__qualname__}:\n  - {listing}\n"
            "Write an AggregateMapper by hand for aggregates that are not flat."
        )


class AlchemyMapperAdapter[A: Aggregate, O: HasId](
    AggregateMapper[A, O], abstract=True
):
    """Adapts any aggregate mapper to SQLAlchemy.

    Repositories apply it automatically, so you normally never create one
    yourself. It adds two things the unit of work relies on:

    * `identity_scope`: the BASE class of the stored class's inheritance
      hierarchy, which is what the database means by "same table". A
      `CandidateORM` and a `RecruiterORM` are both scoped to `UserORM`, so one
      id is one row whatever its subclass.
    * the optimistic-lock bump: after the wrapped mapper updated the stored
      object, the version is incremented. SQLAlchemy only bumps the version of
      a row it UPDATEs, so a change that only touches child rows would otherwise
      leave the version alone, and two concurrent edits of different children
      would both succeed. With the explicit bump, any change to the aggregate
      bumps the root version exactly once.

    The unit of work only calls `update_orm_from_agg` for aggregates that
    changed, so every call here is a real change.

    Args:
        inner: The mapper to wrap.
        version_attr: Name of the version attribute, or `None` for aggregates
            that opted out of optimistic locking.
    """

    def __init__(
        self, inner: AggregateMapper[A, O], *, version_attr: str | None
    ) -> None:
        self._inner = inner
        self._version_attr = version_attr
        # Instance-level, mirroring the wrapped mapper (the class is unbound).
        self.aggregate_cls = inner.aggregate_cls
        self.orm_cls = inner.orm_cls
        self._scope: type = sa_inspect(inner.orm_cls).base_mapper.class_

    @property
    def identity_scope(self) -> type:
        return self._scope

    def orm_to_agg(self, orm: O) -> A:
        return self._inner.orm_to_agg(orm)

    def agg_to_orm(self, agg: A) -> O:
        return self._inner.agg_to_orm(agg)

    def update_orm_from_agg(self, orm: O, agg: A) -> None:
        self._inner.update_orm_from_agg(orm, agg)
        if self._version_attr is not None:
            # Setting the attribute explicitly makes SQLAlchemy use this value
            # instead of its own generator, so the version goes up by exactly one.
            setattr(orm, self._version_attr, getattr(orm, self._version_attr) + 1)


def _version_key(sa_mapper: Mapper[Any]) -> str | None:
    """Attribute name of the optimistic-lock column, if the model has one."""
    column = sa_mapper.version_id_col
    return None if column is None else sa_mapper.get_property_by_column(column).key


def _discriminator_key(sa_mapper: Mapper[Any]) -> str | None:
    """Attribute name of the polymorphic discriminator column, if any."""
    column = sa_mapper.polymorphic_on
    if column is None:
        return None
    try:
        return sa_mapper.get_property_by_column(column).key
    except Exception:  # discriminator is an expression, not a plain column
        return None
