"""Test tooling for the persistence layer.

* `InMemoryRepository`: a fake repository for testing application services
  without a database.
* `assert_mapper_round_trip`: checks that a mapper loses nothing.

Both ship with the library, so every project can test its persistence the same
way.
"""

from abc import ABC
from collections.abc import Hashable, Iterable
from typing import Any, ClassVar, TypeVar, cast, get_origin, override
from uuid import UUID, uuid4

from fast_ddd.application.ports.repository import Repository, UnsupportedCapabilityError
from fast_ddd.domain.aggregate import Aggregate
from fast_ddd.generics import TypeBindingResolver
from fast_ddd.infrastructure.persistence.mapper import AggregateMapper
from fast_ddd.infrastructure.persistence.uow_identity_map import capture_snapshot


def assert_mapper_round_trip(
    mapper: AggregateMapper[Any, Any], agg: Aggregate, *, check_update: bool = True
) -> None:
    """Assert that a mapper stores and restores an aggregate without losing data.

    It checks, in order:

    1. `agg_to_orm` then `orm_to_agg` yields an aggregate with an equal snapshot;
    2. if `check_update` is true, `update_orm_from_agg` on that stored object
       with the restored aggregate leaves the stored form unchanged (an update
       with no changes must be a no-op).

    It does not touch a database. The stored object is built and read in
    memory, so database-side behavior (server defaults, constraints,
    relationship loading) is not exercised: test that with a repository test.

    Raises:
        AssertionError: With a message naming the step that failed.
    """
    expected = agg.to_snapshot()
    orm = mapper.agg_to_orm(agg)
    restored = mapper.orm_to_agg(orm)
    actual = restored.to_snapshot()
    assert actual == expected, (
        f"{type(mapper).__name__}: restoring an aggregate changed its snapshot\n"
        f"  stored:   {expected!r}\n  restored: {actual!r}"
    )
    if check_update:
        mapper.update_orm_from_agg(orm, restored)
        again = mapper.orm_to_agg(orm).to_snapshot()
        assert again == expected, (
            f"{type(mapper).__name__}: an update with no changes altered the "
            f"stored form\n  expected: {expected!r}\n  actual:   {again!r}"
        )


class InMemoryRepository[A: Aggregate, I = UUID](Repository[A, I], ABC):
    """A repository that keeps snapshots in a dictionary, for tests.

    Type parameters:
        A: The aggregate class.
        I: The aggregate's id type.

    It has no unit of work behind it: call `commit()` or `rollback()` yourself,
    at the point where your unit of work would commit or roll back.

    It behaves like a database-backed repository inside one unit of work:

    * `get_by_id` returns a fresh aggregate built from the stored snapshot, and
      the same object again until the session ends;
    * `add`, `remove` and changes to loaded aggregates are only written to the
      "database" by `commit()`, and discarded by `rollback()`;
    * writing uses `to_snapshot()`, so invariants are validated like in
      production, and only aggregates that actually changed are written.

    Bind the aggregate class by parametrizing, as with real repositories, and
    add the lookups your application needs:
        ```python
        class InMemoryOrders(InMemoryRepository[Order]):
            async def get_by_token(self, token: str) -> Order | None:
                for snapshot in self._stored_snapshots():
                    if snapshot.token == token:
                        return self._load(snapshot)
                return None
        ```
    """

    # region Filled in by __init_subclass__.
    aggregate_cls: ClassVar[type[Any]]
    id_cls: ClassVar[type[Any]]
    # endregion

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        resolved = TypeBindingResolver(cls, InMemoryRepository, min_args=2).resolve()
        if len(resolved) == 1:
            agg_arg, id_arg = resolved[0]
            if not isinstance(agg_arg, TypeVar):
                cls.aggregate_cls = get_origin(agg_arg) or agg_arg
            if not isinstance(id_arg, TypeVar):
                cls.id_cls = get_origin(id_arg) or id_arg

    def __init__(self, aggregate_cls: type[A] | None = None) -> None:
        agg_cls = aggregate_cls or getattr(type(self), "aggregate_cls", None)
        if agg_cls is None:
            raise TypeError(
                f"{type(self).__name__} needs an aggregate class: parametrize "
                "InMemoryRepository (InMemoryRepository[Order]) or pass it in"
            )
        self._aggregate_cls: type[A] = agg_cls
        self._rows: dict[Hashable, object] = {}  # committed snapshots
        self._tracked: dict[Hashable, A] = {}
        self._baselines: dict[Hashable, object] = {}
        self._new: set[Hashable] = set()
        self._removed: set[Hashable] = set()

    # -- Repository contract ------------------------------------------------
    @override
    async def get_by_id(self, id_: I) -> A | None:
        """Return the tracked aggregate for `id_`, building it from a snapshot if needed.

        Within this repository's session the same object is returned on every call.
        Returns `None` if the id is unknown or was removed in this session.
        """
        if id_ in self._removed:
            return None
        if id_ in self._tracked:
            return self._tracked[id_]
        snapshot = self._rows.get(id_)
        return None if snapshot is None else self._load(snapshot)

    @override
    def add(self, agg: A) -> None:
        """Track a new aggregate for insertion on `commit()`.

        Raises:
            ValueError: If an aggregate with the same id is already stored or tracked.
        """
        if agg.id in self._rows or agg.id in self._tracked:
            raise ValueError(
                f"{type(agg).__name__}({agg.id}) already exists; add() is only for "
                "brand-new aggregates"
            )
        self._tracked[agg.id] = agg
        self._new.add(agg.id)

    @override
    def remove(self, agg: A) -> None:
        """Schedule an aggregate for deletion on `commit()`.

        If the aggregate was added in this session and never committed, the pending
        insert is canceled instead.
        """
        if agg.id in self._new:  # never written: cancel the insert
            self._new.discard(agg.id)
            self._tracked.pop(agg.id, None)
            return
        self._removed.add(agg.id)

    @override
    async def get_by_id_for_update(self, id_: I, *, nowait: bool = False) -> A | None:
        """Same as `get_by_id`: with no concurrency there is nothing to lock."""
        return await self.get_by_id(id_)

    @override
    async def next_id(self) -> I:
        """Generate the next id for the bound id type.

        Supports `UUID` and `int`. For `int`, the next id is one more than the highest
        known integer id, or `1` if there are none.

        Raises:
            UnsupportedCapabilityError: If the id type is neither `UUID` nor `int`.
        """
        id_cls = getattr(type(self), "id_cls", UUID)
        if id_cls is UUID:
            return cast(I, uuid4())
        if id_cls is int:
            known = [k for k in [*self._rows, *self._tracked] if isinstance(k, int)]
            return cast(I, max(known, default=0) + 1)
        raise UnsupportedCapabilityError(
            f"{type(self).__name__} cannot generate ids of type {id_cls!r}"
        )

    # -- Session control (plays the part of the unit of work) -----------------------------

    def commit(self) -> None:
        """Write new, changed and removed aggregates, then end the session.

        Raises whatever `to_snapshot()` raises if an aggregate violates its
        invariants, and then writes nothing.
        """
        writes: dict[Hashable, object] = {}
        for id_ in self._new:
            writes[id_] = self._tracked[id_].to_snapshot()
        for id_, agg in self._tracked.items():
            if id_ in self._new or id_ in self._removed:
                continue
            if capture_snapshot(agg) != self._baselines[id_]:
                writes[id_] = agg.to_snapshot()
        self._rows.update(writes)
        for id_ in self._removed:
            self._rows.pop(id_, None)
        self.rollback()

    def rollback(self) -> None:
        """Discard everything not committed and end the session."""
        self._tracked.clear()
        self._baselines.clear()
        self._new.clear()
        self._removed.clear()

    # -- Inspection and helpers for subclasses ---------------------------------------------

    @property
    def snapshots(self) -> dict[Hashable, Any]:
        """A copy of the committed snapshots, by id. Handy in assertions."""
        return dict(self._rows)

    def seed(self, *aggregates: A) -> None:
        """Put aggregates straight into the committed data, as if saved earlier."""
        for agg in aggregates:
            self._rows[agg.id] = agg.to_snapshot()

    def _stored_snapshots(self) -> Iterable[Any]:
        """Committed snapshots (excluding removed ones) for custom lookups."""
        return [s for id_, s in self._rows.items() if id_ not in self._removed]

    def _load(self, snapshot: Any) -> A:
        """Return the tracked aggregate for a stored snapshot, building it once."""
        if snapshot.id in self._tracked:
            return self._tracked[snapshot.id]
        agg = self._aggregate_cls(snapshot)
        self._tracked[agg.id] = agg
        self._baselines[agg.id] = capture_snapshot(agg)
        return agg
