"""Mapper contract: how an aggregate is turned into a stored object and back.

The domain knows nothing about storage, and storage knows nothing about the
domain, so a *mapper* sits between them. Each concrete aggregate has one
mapper. The mapper works on aggregates, because that is what the unit of work
tracks, and it uses `aggregate.to_snapshot()` and the aggregate's constructor
internally, so it never reaches into private state.

This module has no database dependency. "ORM class" below means whatever the
backend stores an aggregate as (a SQLAlchemy model, a Beanie document, ...).
"""

from abc import ABC, abstractmethod
from typing import Any, ClassVar, TypeVar, get_origin

from fast_ddd.domain.aggregate import Aggregate
from fast_ddd.domain.entity import HasId
from fast_ddd.generics import TypeBindingResolver, describe_arguments


class AggregateMapper[A: Aggregate, O: HasId](ABC):
    """Mapper contract between an aggregate and its stored form.

    Type Parameters:
        A: The aggregate class.
        O: The stored object (ORM model) class.

    Bind the two classes by parametrizing the base, directly or through a
    generic intermediate base:
        ```python
        class OrderMapper(AggregateMapper[Order, OrderORM]):
            def orm_to_agg(self, orm): ...
        ```

    Note:
        Intermediate bases that are never instantiated are declared with
        `abstract=True`.

    """

    # region Filled in by __init_subclass__; do not declare them in subclasses.
    aggregate_cls: type[Any]
    orm_cls: type[Any]
    # endregion

    def __init_subclass__(cls, *, abstract: bool = False, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)

        resolved = TypeBindingResolver(cls, AggregateMapper, min_args=2).resolve()
        if not resolved:
            if not abstract and not hasattr(cls, "aggregate_cls"):
                raise TypeError(
                    f"{cls.__qualname__} must bind its aggregate and ORM classes: "
                    "parametrize AggregateMapper, directly or through a generic "
                    "base (e.g. AggregateMapper[Order, OrderORM]), "
                    "or declare it with abstract=True"
                )
            return
        if len(resolved) > 1:
            options = "; ".join(f"({describe_arguments(r)})" for r in resolved)
            raise TypeError(
                f"{cls.__qualname__} inherits conflicting mapper parametrizations: "
                f"{options}"
            )

        agg_arg, orm_arg = resolved[0]
        if isinstance(agg_arg, TypeVar) or isinstance(orm_arg, TypeVar):
            if not abstract:
                raise TypeError(
                    f"{cls.__qualname__} leaves the aggregate/ORM types unresolved; "
                    "subscript every generic base with concrete classes "
                    "or declare it with abstract=True"
                )
            return

        agg_cls = get_origin(agg_arg) or agg_arg
        orm_cls = get_origin(orm_arg) or orm_arg
        if not (isinstance(agg_cls, type) and issubclass(agg_cls, Aggregate)):
            raise TypeError(
                f"{cls.__qualname__}: the first type argument must be an Aggregate "
                f"class, got {agg_arg!r}"
            )
        if not isinstance(orm_cls, type):
            raise TypeError(
                f"{cls.__qualname__}: the second type argument must be a class, "
                f"got {orm_arg!r}"
            )
        cls.aggregate_cls = agg_cls
        cls.orm_cls = orm_cls

    @property
    def identity_scope(self) -> type:
        """The class that scopes ids in the identity map.

        Ids are only unique within one table (or collection), so the unit of
        work keys its identity map by `(identity_scope, id)`. By default this
        is `orm_cls`. A backend overrides it when several ORM classes share
        one table, as with table inheritance, where the scope is the base
        class.
        """
        return self.orm_cls

    @abstractmethod
    def orm_to_agg(self, orm: O) -> A:
        """Reconstruct an aggregate from its stored form.

        Build the aggregate's snapshot from the stored data and pass it to the
        aggregate's constructor.
        """
        ...

    @abstractmethod
    def agg_to_orm(self, agg: A) -> O:
        """Create a NEW stored object from an aggregate, children included.

        Use `agg.to_snapshot()`: it validates the aggregate's invariants, so an
        inconsistent aggregate can never be written.
        """
        ...

    @abstractmethod
    def update_orm_from_agg(self, orm: O, agg: A) -> None:
        """Mutate an EXISTING stored object in place from the aggregate's state.

        Create, update and remove child objects as needed, so that the stored
        form matches `agg.to_snapshot()`. It is only called for aggregates that
        actually changed.
        """
        ...


class PolymorphicMapper[A: Aggregate, O: HasId](
    AggregateMapper[A, O], ABC, abstract=True
):
    """Mapper for a base aggregate whose concrete subclasses have their own mappers.

    Each concrete aggregate keeps its own mapper. This class only dispatches:
    by the stored object's class when loading, and by the aggregate's class
    when saving. List the concrete mappers in `mappers`:
        ```python
        class UserMapper(PolymorphicMapper[User, UserORM]):
            mappers = (CandidateMapper, RecruiterMapper)
        ```
    The mappers are instantiated once, so they must not need constructor
    arguments. Dispatch walks the class hierarchy, so a subclass of a mapped
    class uses its parent's mapper.
    """

    mappers: ClassVar[tuple[type[AggregateMapper[Any, Any]], ...]]

    def __init_subclass__(cls, *, abstract: bool = False, **kwargs: Any) -> None:
        super().__init_subclass__(abstract=abstract, **kwargs)
        if abstract:
            return
        mappers = getattr(cls, "mappers", None)
        if not mappers:
            raise TypeError(
                f"{cls.__qualname__} must list its concrete mappers in `mappers`"
            )
        seen_aggregates: set[type] = set()
        seen_orms: set[type] = set()
        for mapper_cls in mappers:
            agg_cls = getattr(mapper_cls, "aggregate_cls", None)
            orm_cls = getattr(mapper_cls, "orm_cls", None)
            if agg_cls is None or orm_cls is None:
                raise TypeError(
                    f"{cls.__qualname__}: {mapper_cls!r} is not a bound AggregateMapper"
                )
            if not issubclass(agg_cls, cls.aggregate_cls):
                raise TypeError(
                    f"{cls.__qualname__}: {mapper_cls.__qualname__} maps "
                    f"{agg_cls.__qualname__}, which is not a {cls.aggregate_cls.__qualname__}"
                )
            if not issubclass(orm_cls, cls.orm_cls):
                raise TypeError(
                    f"{cls.__qualname__}: {mapper_cls.__qualname__} maps "
                    f"{orm_cls.__qualname__}, which is not a {cls.orm_cls.__qualname__}"
                )
            if agg_cls in seen_aggregates or orm_cls in seen_orms:
                raise TypeError(
                    f"{cls.__qualname__}: two mappers handle "
                    f"{agg_cls.__qualname__} / {orm_cls.__qualname__}"
                )
            seen_aggregates.add(agg_cls)
            seen_orms.add(orm_cls)

    def __init__(self) -> None:
        instances = [mapper_cls() for mapper_cls in self.mappers]
        self._by_orm = {m.orm_cls: m for m in instances}
        self._by_agg = {m.aggregate_cls: m for m in instances}

    def orm_to_agg(self, orm: O) -> A:
        return self._for_orm(type(orm)).orm_to_agg(orm)

    def agg_to_orm(self, agg: A) -> O:
        return self._for_agg(type(agg)).agg_to_orm(agg)

    def update_orm_from_agg(self, orm: O, agg: A) -> None:
        mapper = self._for_agg(type(agg))
        if not isinstance(orm, mapper.orm_cls):
            raise TypeError(f"Invalid orm class {type(orm)}")
        mapper.update_orm_from_agg(orm, agg)

    def _for_orm(self, orm_type: type) -> AggregateMapper[Any, Any]:
        for klass in orm_type.__mro__:
            if klass in self._by_orm:
                return self._by_orm[klass]
        raise TypeError(f"Unsupported subclass of {self.orm_cls.__name__}: {orm_type}")

    def _for_agg(self, agg_type: type) -> AggregateMapper[Any, Any]:
        for klass in agg_type.__mro__:
            if klass in self._by_agg:
                return self._by_agg[klass]
        raise TypeError(
            f"Unsupported subclass of {self.aggregate_cls.__name__}: {agg_type}"
        )
