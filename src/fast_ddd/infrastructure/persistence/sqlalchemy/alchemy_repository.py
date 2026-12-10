"""Async SQLAlchemy repository base class.

Subclass `AlchemyRepository` to give an aggregate a repository. It handles
loading, change tracking, optimistic and pessimistic locking and bulk
statements; you add the queries your application needs.
"""

import types
from abc import ABC
from collections.abc import Sequence as SequenceABC
from typing import (
    Any,
    ClassVar,
    NamedTuple,
    Protocol,
    TypeVar,
    cast,
    get_origin,
    override,
)
from uuid import UUID, uuid4

from sqlalchemy import Select, delete, select
from sqlalchemy import Sequence as SaSequence
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.interfaces import ORMOption

from fast_ddd.application.ports.repository import Repository, UnsupportedCapabilityError
from fast_ddd.domain.aggregate import Aggregate
from fast_ddd.generics import TypeBindingResolver, describe_arguments
from fast_ddd.infrastructure.persistence.exceptions import (
    LockNotAvailableError,
    StaleAggregateError,
)
from fast_ddd.infrastructure.persistence.mapper import AggregateMapper
from fast_ddd.infrastructure.persistence.sqlalchemy.dialects import (
    DialectCapabilities,
    capabilities_for,
    insert_values,
    is_lock_not_available,
)
from fast_ddd.infrastructure.persistence.sqlalchemy.mapper import (
    AlchemyMapperAdapter,
    FlatAggregateMapper,
    _version_key,
)
from fast_ddd.infrastructure.persistence.sqlalchemy.orm import AggregateOrmT
from fast_ddd.infrastructure.persistence.uow_identity_map import (
    Entry,
    Status,
    UowIdentityMap,
    capture_snapshot,
)


class AlchemyUowLike(Protocol):
    """The part of a unit of work that a repository needs.

    A session and an identity map. Any object with these two members works, so
    a repository can also be tested with a small stand-in instead of a full
    unit of work.
    """

    @property
    def session(self) -> AsyncSession: ...

    @property
    def identity_map(self) -> UowIdentityMap: ...


class _Prepared(NamedTuple):
    mapper_cls: type[AggregateMapper[Any, Any]]
    version_attr: str | None


class AlchemyRepository[A: Aggregate, O: AggregateOrmT, I = UUID](
    Repository[A, I], ABC
):
    """Base class for async SQLAlchemy repositories.

    Every aggregate this repository returns goes through `_hydrate`, the ONLY
    path from a stored row to a tracked aggregate, so identity and change
    tracking cannot be bypassed.

    Type Parameters:
        A: The aggregate class.
        O: The stored (SQLAlchemy model) class.
        I: The aggregate's id type. Defaults to `UUID`.

    Attributes:
        mapper_cls: The aggregate mapper. If unset, a `FlatAggregateMapper` is derived, which
            auto-applies an Active Record Pattern. Aggregates with inner entities or value
            objects need an explicit mapper.
        load_options: Loader options applied to every query built with `_select()` and to
            `get_by_id`. List what the mapper reads, because relationships are usually
            `lazy="raise"` in async code, e.g. `selectinload(...)`.
        versioned: Optimistic locking, on by default. The model must have a version column
            (`VersionedMixin`); set this to `False` to opt out explicitly.
        id_sequence: A SQLAlchemy `Sequence` that `next_id()` draws from, for non-UUID ids on
            databases with sequences.

    Bind the aggregate, the stored class and (if it is not a UUID) the id type
    by parametrizing the base.
        ```python
        class SqlTokenRepository(AlchemyRepository[Token, TokenORM]):
            async def get_by_token(self, token: str) -> Token | None:
                return await self._fetch_one(
                    self._select().where(TokenORM.token == token)
                )
        ```

    Note:
        Polymorphic aggregates (table inheritance):
        in async code a subclass's own columns must be loaded together with the base row,
        because lazily loading them later would do I/O outside the event loop.
        Configure the subclass models with `polymorphic_load="selectin"`,
        or add `selectin_polymorphic(Base, [Sub1, Sub2])` to `load_options`.
    """

    # region: - Filled in by __init_subclass__; do not declare them in subclasses. -
    # The aggregate class, taken from the parametrization.
    aggregate_cls: ClassVar[type[Any]]

    # The stored class, taken from the parametrization.
    orm_cls: ClassVar[type[Any]]

    # The id type, taken from the parametrization (`UUID` by default).
    id_cls: ClassVar[type[Any]]

    # filled in by _prepare
    _prepared: ClassVar[_Prepared | None] = None
    # endregion

    mapper_cls: ClassVar[type[AggregateMapper[Any, Any]]]
    load_options: ClassVar[tuple[ORMOption, ...]] = ()
    versioned: ClassVar[bool] = True
    id_sequence: ClassVar[SaSequence | None] = None

    def __init_subclass__(cls, *, abstract: bool = False, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)

        resolved = TypeBindingResolver(cls, AlchemyRepository, min_args=3).resolve()
        if not resolved:
            if not abstract and not hasattr(cls, "aggregate_cls"):
                raise TypeError(
                    f"{cls.__qualname__} must bind its aggregate and ORM classes: "
                    "parametrize AlchemyRepository, directly or through a generic "
                    "base (e.g. AlchemyRepository[Order, OrderORM]), "
                    "or declare it with abstract=True"
                )
            return
        if len(resolved) > 1:
            options = "; ".join(f"({describe_arguments(r)})" for r in resolved)
            raise TypeError(
                f"{cls.__qualname__} inherits conflicting repository parametrizations: "
                f"{options}"
            )
        agg_arg, orm_arg, id_arg = resolved[0]
        if any(isinstance(a, TypeVar) for a in (agg_arg, orm_arg, id_arg)):
            if not abstract:
                raise TypeError(
                    f"{cls.__qualname__} leaves the aggregate/ORM/id types unresolved; "
                    "subscript every generic base with concrete classes "
                    "or declare it with abstract=True"
                )
            return
        agg_cls = get_origin(agg_arg) or agg_arg
        if not (isinstance(agg_cls, type) and issubclass(agg_cls, Aggregate)):
            raise TypeError(
                f"{cls.__qualname__}: the first type argument must be an Aggregate "
                f"class, got {agg_arg!r}"
            )
        cls.aggregate_cls = agg_cls
        cls.orm_cls = get_origin(orm_arg) or orm_arg
        cls.id_cls = cast(type[Any], get_origin(id_arg) or id_arg)

    def __init__(self, uow: AlchemyUowLike) -> None:
        self._uow = uow
        prepared = self._prepare()
        self._mapper: AlchemyMapperAdapter[Any, Any] = AlchemyMapperAdapter(
            prepared.mapper_cls(), version_attr=prepared.version_attr
        )
        self._scope = self._mapper.identity_scope

    @property
    def _session(self) -> AsyncSession:
        """The unit of work's session, read on EVERY use.

        Reading it through the unit of work (instead of keeping a reference)
        is what makes a repository used outside its transaction fail with
        `UnitOfWorkStateError`, rather than silently starting a new one.
        """
        return self._uow.session

    @classmethod
    def validate(cls) -> None:
        """Check the repository's configuration.

        This runs automatically the first time a repository is created, and the
        result is cached. Call it yourself at start-up or in a test to fail
        early. It does not run when the class is defined, because SQLAlchemy
        configures all models together and that fails until every model has
        been imported.

        Raises:
            TypeError: If the model has no version column while `versioned` is
                true, or a derived flat mapper does not fit the model.
        """
        cls._prepare()

    @classmethod
    def _prepare(cls) -> _Prepared:
        """The validated, cached configuration instances need."""
        cached = cls.__dict__.get("_prepared")
        if cached is not None:
            return cached
        mapper_cls = getattr(cls, "mapper_cls", None)
        if mapper_cls is None:
            # Not given: derive the trivial mapper. FlatAggregateMapper reports
            # precisely why it does not fit when the aggregate is not flat.
            base = cast(Any, FlatAggregateMapper)[cls.aggregate_cls, cls.orm_cls]
            mapper_cls = types.new_class(
                f"{cls.aggregate_cls.__name__}FlatMapper",
                (base,),
            )
        sa_mapper = sa_inspect(cls.orm_cls)
        version_attr = _version_key(sa_mapper)
        if cls.versioned and version_attr is None:
            raise TypeError(
                f"{cls.__qualname__}: {cls.orm_cls.__name__} has no version column. "
                "Add VersionedMixin for optimistic locking, or set `versioned = False` "
                "on the repository to opt out."
            )
        if not cls.versioned:
            version_attr = None  # opted out: never bump, even if the column exists
        prepared = _Prepared(mapper_cls, version_attr)
        cls._prepared = prepared
        return prepared

    # -- Queries ------------------------------------------------------------

    @override
    async def get_by_id(self, id_: I) -> A | None:
        if self._uow.identity_map.is_removed(self._scope, cast(Any, id_)):
            return None
        return self._hydrate(await self._get_by_id(id_))

    @override
    async def get_by_id_for_update(self, id_: I, *, nowait: bool = False) -> A | None:
        """Fetch an aggregate and lock its row until the transaction ends.

        Only the root row is locked (the aggregate boundary), which is also
        what PostgreSQL allows when the query joins other tables.

        If the aggregate is already loaded in this unit of work, it is
        refreshed from the database in place, so you always work with the data
        as it is under the lock. Refreshing would discard unsaved edits, so an
        aggregate that has been changed is refused: take the lock first, then
        change the aggregate.

        Raises:
            UnsupportedCapabilityError: The database has no row locks (SQLite),
                or no NOWAIT when `nowait` is requested.
            StaleAggregateError: The aggregate is tracked and has unsaved changes
                (or is new, so there is nothing stored to lock).
            LockNotAvailableError: `nowait` was requested and another
                transaction holds the lock.
        """
        caps = self._lock_capabilities(nowait)
        entry = self._uow.identity_map.get_entry(self._scope, cast(Any, id_))
        if entry is not None:
            if entry.status is Status.REMOVED:
                return None
            self._ensure_refreshable(entry, id_)

        orm = await self._select_for_update(id_, nowait, caps)
        if orm is None:
            return None
        if entry is None:
            return self._hydrate(orm)
        return self._refresh_tracked(entry, orm)

    def _lock_capabilities(self, nowait: bool) -> DialectCapabilities:
        """Return the database's capabilities, after checking it can take the lock."""
        dialect = self._session.get_bind().dialect.name
        caps = capabilities_for(dialect)
        if not caps.row_locks:
            raise UnsupportedCapabilityError(
                f"{dialect} does not support row locks, so get_by_id_for_update() "
                "is unavailable"
            )
        if nowait and not caps.nowait:
            raise UnsupportedCapabilityError(f"{dialect} does not support NOWAIT locks")
        return caps

    def _ensure_refreshable(self, entry: Entry, id_: I) -> None:
        """Refuse to refresh an aggregate that is new or has unsaved changes."""
        if entry.status is not Status.CLEAN:
            raise StaleAggregateError(
                f"{self.aggregate_cls.__name__}({id_}) was added in this unit of "
                "work, so there is no stored row to lock"
            )
        if self._uow.identity_map.has_changed(entry):
            raise StaleAggregateError(
                f"{self.aggregate_cls.__name__}({id_}) has unsaved changes; "
                "lock it before changing it"
            )

    async def _select_for_update(
        self, id_: I, nowait: bool, caps: DialectCapabilities
    ) -> O | None:
        """Re-read the root row under a lock, translating lock conflicts."""
        stmt = (
            select(self.orm_cls)
            .where(self.orm_cls.id == id_)
            .options(*self.load_options)
            .with_for_update(nowait=nowait, of=self.orm_cls)
            .execution_options(populate_existing=True)  # re-read even if already loaded
        )
        try:
            result = await self._session.execute(stmt)
        except DBAPIError as exc:
            if is_lock_not_available(exc, caps):
                raise LockNotAvailableError() from exc
            raise
        return result.scalars().unique().one_or_none()

    def _refresh_tracked(self, entry: Entry, orm: O) -> A:
        """Refresh the SAME tracked aggregate object from the freshly read row."""
        fresh = self._mapper.orm_to_agg(orm)
        entry.agg.refresh_from(capture_snapshot(fresh))
        self._uow.identity_map.rebaseline(entry)
        return cast(A, entry.agg)

    @override
    async def next_id(self) -> I:
        """A fresh id: a `uuid4` for UUID ids, a sequence value otherwise.

        Sequence ids need `id_sequence` and a database with sequences. Override
        `_id_from_sequence_value` when the id is a value object.

        Raises:
            UnsupportedCapabilityError: If ids of this type cannot be generated here.
        """
        if self.id_sequence is None:
            if self.id_cls is UUID:
                return cast(I, uuid4())
            raise UnsupportedCapabilityError(
                f"{type(self).__name__} cannot generate {self.id_cls!r} ids: "
                "set `id_sequence` or override next_id()"
            )
        dialect = self._session.get_bind().dialect.name
        if not capabilities_for(dialect).sequences:
            raise UnsupportedCapabilityError(
                f"{dialect} has no sequences for next_id()"
            )
        value = await self._session.scalar(self.id_sequence.next_value())
        return self._id_from_sequence_value(cast(int, value))

    def _id_from_sequence_value(self, value: int) -> I:
        """Turn a raw sequence number into an id. Override for value-object ids."""
        return cast(I, value)

    # -- Commands -----------------------------------------------------------

    @override
    def add(self, agg: A) -> None:
        self._uow.identity_map.register_new(agg, self._mapper)

    @override
    def remove(self, agg: A) -> None:
        self._uow.identity_map.register_removed(agg, self._mapper)

    # -- Hooks and helpers for subclasses ----------------------------------------------

    async def _get_by_id(self, id_: I) -> O | None:
        """Load the stored object by primary key, applying `load_options`.

        Override for loading that cannot be expressed as options.
        """
        return await self._session.get(
            self.orm_cls, id_, options=list(self.load_options)
        )

    def _select(self) -> Select[tuple[O]]:
        """A `SELECT` of the stored class with `load_options` already applied.

        Build every custom query on this, so a relationship the mapper reads is
        never left unloaded.
        """
        return select(self.orm_cls).options(*self.load_options)

    async def _fetch_one(self, stmt: Select[tuple[O]]) -> A | None:
        """Run a query that returns at most one row and return its aggregate."""
        result = await self._session.execute(stmt)
        orm = cast(O | None, result.scalars().unique().one_or_none())
        return self._hydrate(orm)

    async def _fetch_all(self, stmt: Select[tuple[O]]) -> list[A]:
        """Run a query and return its aggregates, in order, without duplicates.

        Joined eager loads of collections repeat parent rows; `unique()` is
        required for them and is applied here.
        """
        result = await self._session.execute(stmt)
        orms = cast(list[O], result.scalars().unique().all())
        found = [self._hydrate(orm) for orm in orms]
        return [agg for agg in found if agg is not None]

    def _hydrate(self, orm: O | None) -> A | None:
        """The ONLY path by which a stored row becomes a tracked aggregate.

        Returns the aggregate already tracked for this row, if there is one;
        `None` for a missing row and for one removed in this unit of work.
        """
        if orm is None:
            return None
        imap = self._uow.identity_map
        id_ = cast(Any, orm.id)
        if imap.is_removed(self._scope, id_):
            return None
        existing = imap.get_clean(self._scope, id_)
        if existing is not None:
            return cast(A, existing)
        agg = self._mapper.orm_to_agg(orm)
        imap.register_clean(agg, orm, self._mapper)
        return cast(A, agg)

    # -- Bulk statements (bypass change tracking) -------------------------------------------

    async def _delete_where(self, *criteria: Any) -> list[I]:
        """Delete rows with one statement and stop tracking them.

        A bulk statement changes rows behind the unit of work's back, so any
        tracked aggregate for those rows would be stale and could later be
        UPDATEd (and fail). The deleted ids are collected (`RETURNING` where the
        database has it, otherwise a prior `SELECT`) and evicted from the
        identity map. Events recorded on evicted aggregates are dropped.

        Only the aggregate's own table is touched: delete child rows with
        `ON DELETE CASCADE`.

        Returns:
            The ids of the deleted rows.
        """
        bind = self._session.get_bind()
        if bind.dialect.delete_returning:
            stmt = delete(self.orm_cls).where(*criteria).returning(self.orm_cls.id)
            result = await self._session.execute(
                stmt.execution_options(synchronize_session=False)
            )
            ids = list(result.scalars().all())
        else:
            found = await self._session.execute(
                select(self.orm_cls.id).where(*criteria)
            )
            ids = list(found.scalars().all())
            await self._session.execute(
                delete(self.orm_cls)
                .where(*criteria)
                .execution_options(synchronize_session=False)
            )
        self._uow.identity_map.evict(self._scope, cast(Any, ids))
        return cast(list[I], ids)

    # -- Internal commands --------------------------------------------------

    async def _insert_if_not_exist(
        self, aggs: SequenceABC[A], index_elements: SequenceABC[Any]
    ) -> list[I]:
        """Insert aggregates whose row does not exist yet; return the inserted ids.

        One statement, conflict-safe (`ON CONFLICT DO NOTHING`), for PostgreSQL
        and SQLite. Aggregates that were inserted are tracked so that their
        domain events are published.

        FLAT aggregates only: just the aggregate's own table is written, so
        inner entities stored in other tables are not. Use `add()` for those.

        Raises:
            UnsupportedCapabilityError: If the database has no conflict-safe insert.
        """
        if not aggs:
            return []
        dialect = self._session.get_bind().dialect.name
        factory = capabilities_for(dialect).insert_ignore
        if factory is None:
            raise UnsupportedCapabilityError(
                f"{dialect} has no conflict-safe bulk insert for _insert_if_not_exist()"
            )
        rows = [insert_values(self._mapper.agg_to_orm(agg)) for agg in aggs]
        result = await self._session.execute(
            factory(self.orm_cls, rows, index_elements)
        )
        inserted = set(result.scalars().all())
        for agg in aggs:
            if agg.id in inserted:
                self._uow.identity_map.register_inserted_for_events(agg, self._mapper)
        return cast(list[I], list(inserted))
