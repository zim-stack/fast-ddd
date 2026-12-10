"""The aggregate registry (identity map) of one unit of work.

Repositories register here every aggregate they load, add or remove. At
commit the unit of work walks the registry and writes what changed.

Three properties matter:

* **One object per aggregate.** Loading the same row twice inside one unit of
  work returns the same Python object.
* **Ids are scoped.** Ids are only unique within one table, so entries are
  keyed by `(identity scope, id)`, not by id alone. An `Order(1)` and a
  `Candidate(1)` never collide, whatever the id type. The scope is supplied by
  the aggregate's mapper (`AggregateMapper.identity_scope`).
* **Changes are detected by value.** When an aggregate is loaded its snapshot
  is remembered as a *baseline*. At commit only aggregates whose current
  snapshot differs from the baseline are written, so merely reading an
  aggregate costs no write, no version bump and no invariant validation.
* **Events come out in a stable order.** Each aggregate's own events always
  keep the order they were recorded in. Across aggregates they are merged by
  `occurred_at`, with ties broken by registration order (see
  `pull_recorded_events`).

Everything here requires an open transaction: registering, loading or removing
an aggregate outside one raises `UnitOfWorkStateError`, because changes made
then would silently never be written.
"""

import heapq
from collections.abc import Callable, Hashable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import Enum, auto
from typing import Any

from fast_ddd.application.ports.exceptions import UnitOfWorkStateError
from fast_ddd.domain.aggregate import Aggregate
from fast_ddd.domain.entity import Entity
from fast_ddd.domain.events import DomainEvent
from fast_ddd.infrastructure.persistence.mapper import AggregateMapper

_EPOCH = datetime.min.replace(tzinfo=UTC)  # events without a timestamp sort first


class Status(Enum):
    """What the unit of work has to do with a tracked aggregate at commit."""

    NEW = auto()  # registered by add(): insert
    CLEAN = auto()  # loaded from storage: update if changed
    REMOVED = auto()  # registered by remove(): delete
    INSERTED_FOR_EVENTS_ONLY = auto()  # already inserted by a bulk statement


@dataclass
class Entry:
    """One tracked aggregate and what is needed to persist it.

    Attributes:
        agg: The tracked aggregate.
        mapper: The mapper that stores it, or `None` for aggregates that are
            tracked only for their domain events.
        orm: The stored object the aggregate was loaded from, if any.
        status: What the unit of work must do with it at commit.
        scope: The identity scope the aggregate's id belongs to.
        baseline: The aggregate's snapshot at load time, used to detect changes.
    """

    agg: Aggregate
    mapper: AggregateMapper | None
    orm: Any | None
    status: Status
    scope: type
    baseline: object | None = None  # snapshot at load time (CLEAN entries)


@dataclass(frozen=True)
class RecordedEvent:
    """A domain event together with the aggregate that recorded it.

    Attributes:
        event: The domain event.
        aggregate_type: Class name of the aggregate that recorded it.
        aggregate_id: That aggregate's id as a string.
    """

    event: DomainEvent
    aggregate_type: str
    aggregate_id: str


def _occurred_at(event: object) -> datetime:
    """When an event occurred, as an aware datetime, for ordering."""
    stamp = getattr(event, "occurred_at", None)
    if not isinstance(stamp, datetime):
        return _EPOCH
    return stamp if stamp.tzinfo is not None else stamp.replace(tzinfo=UTC)


def capture_snapshot(agg: Aggregate) -> object:
    """Snapshot of an aggregate's current state, without validating invariants.

    Use it to compare an aggregate with an earlier snapshot. To persist an
    aggregate use `to_snapshot()` instead: it validates invariants first, which
    is right for writing, but would make merely *reading* an aggregate fail if
    stored data breaks a rule that was added later.
    """
    return Entity.to_snapshot(agg)


class UowIdentityMap:
    """Aggregate registry for one unit of work.

    Args:
        in_transaction: Returns whether the unit of work currently has an
            open transaction. Registering a new or removed aggregate outside
            one is a programming error.
    """

    def __init__(self, in_transaction: Callable[[], bool]) -> None:
        self._map: dict[tuple[type, Hashable], Entry] = {}
        self._in_transaction = in_transaction

    @property
    def has_pending_writes(self) -> bool:
        """True if an aggregate registered via add() or remove() is unflushed.

        Changes to loaded (CLEAN) aggregates are not counted: that check needs
        a snapshot per aggregate, and this property is meant to be cheap.
        """
        return any(e.status in (Status.NEW, Status.REMOVED) for e in self._map.values())

    # -- Registration API (called by repositories) --------------------------

    def register_new(self, agg: Aggregate, mapper: AggregateMapper) -> None:
        """Register a brand-new aggregate. Called by repositories from `add()`.

        Raises:
            UnitOfWorkStateError: If there is no active transaction.
            ValueError: If the aggregate is already tracked.
        """
        self._ensure_transaction(agg)
        key = (mapper.identity_scope, agg.id)
        existing = self._map.get(key)
        if existing is not None:
            raise ValueError(
                f"Aggregate {agg.__class__.__name__}({agg.id}) is already tracked "
                f"as {existing.status.name} in this unit of work. add() is only "
                f"for brand-new aggregates."
            )
        self._map[key] = Entry(agg, mapper, None, Status.NEW, mapper.identity_scope)

    def register_clean(self, agg: Aggregate, orm: Any, mapper: AggregateMapper) -> None:
        """Register an aggregate that was loaded from storage.

        Called by repositories when they load one. Its snapshot is remembered as
        the baseline for change detection.

        Raises:
            UnitOfWorkStateError: If there is no active transaction. A loaded
                aggregate that is changed outside one would never be written.
            ValueError: If the aggregate is already tracked. Overwriting an
                entry would silently lose a pending insert or delete.
        """
        self._ensure_transaction(agg)
        key = (mapper.identity_scope, agg.id)
        existing = self._map.get(key)
        if existing is not None:
            raise ValueError(
                f"Aggregate {agg.__class__.__name__}({agg.id}) is already tracked "
                f"as {existing.status.name}; it cannot be registered as loaded."
            )
        self._map[key] = Entry(
            agg, mapper, orm, Status.CLEAN, mapper.identity_scope, capture_snapshot(agg)
        )

    def register_removed(self, agg: Aggregate, mapper: AggregateMapper) -> None:
        """Register an aggregate for deletion. Called by repositories from `remove()`.

        Removing an aggregate that was added in the same unit of work simply
        cancels the insert.
        """
        self._ensure_transaction(agg)
        key = (mapper.identity_scope, agg.id)
        existing = self._map.get(key)
        orm = existing.orm if existing else None
        self._map[key] = Entry(agg, mapper, orm, Status.REMOVED, mapper.identity_scope)

    def register_inserted_for_events(
        self, agg: Aggregate, mapper: AggregateMapper
    ) -> None:
        """Track an aggregate that a bulk insert has already written.

        The row is already written; the aggregate is tracked only so that its
        domain events are collected. The mapper supplies the identity scope.
        """
        self._ensure_transaction(agg)
        key = (mapper.identity_scope, agg.id)
        existing = self._map.get(key)
        if existing is not None:
            raise ValueError(
                f"Aggregate {agg.__class__.__name__}({agg.id}) already tracked as "
                f"{existing.status.name}; cannot also register as inserted-for-events."
            )
        self._map[key] = Entry(
            agg, None, None, Status.INSERTED_FOR_EVENTS_ONLY, mapper.identity_scope
        )

    # -- Lookups -----------------------------------------------------------------

    def get_clean(self, scope: type, id_: Hashable) -> Aggregate | None:
        """Return the aggregate already tracked for a loaded row, if any.

        Repositories use it to hand out the same object instead of loading the
        row twice.
        """
        entry = self._map.get((scope, id_))
        return entry.agg if (entry and entry.status is Status.CLEAN) else None

    def is_removed(self, scope: type, id_: Hashable) -> bool:
        """True if the aggregate was removed in this unit of work.

        Repositories use it so that loading a removed aggregate returns `None`
        instead of resurrecting it.
        """
        entry = self._map.get((scope, id_))
        return entry is not None and entry.status is Status.REMOVED

    def get_entry(self, scope: type, id_: Hashable) -> Entry | None:
        """The tracked entry for an aggregate, whatever its status."""
        return self._map.get((scope, id_))

    # -- Change detection -----------------------------------------------------------

    def has_changed(self, entry: Entry) -> bool:
        """True if a loaded aggregate differs from the snapshot taken at load.

        Only CLEAN entries can have changed. The comparison is by value
        (snapshots are frozen and compare field by field) and does not validate
        invariants.
        """
        if entry.status is not Status.CLEAN:
            return False
        return entry.baseline is None or capture_snapshot(entry.agg) != entry.baseline

    def rebaseline(self, entry: Entry) -> None:
        """Take the aggregate's current snapshot as its new baseline.

        Called after an aggregate was refreshed from storage, so the refreshed
        state is not mistaken for a change.
        """
        entry.baseline = capture_snapshot(entry.agg)

    # -- Eviction ---------------------------------------------------------------------

    def evict[K: Hashable](self, scope: type, ids: Iterable[K]) -> list[K]:
        """Stop tracking aggregates that a bulk statement changed behind the unit of work's back.

        Only CLEAN and REMOVED entries are evicted. NEW entries are not in the
        database yet and stay. Evicting a REMOVED entry avoids deleting its row
        a second time.

        Domain events recorded on evicted aggregates are dropped with them.

        Returns:
            The ids that were actually tracked and evicted.
        """
        evicted: list[K] = []
        for id_ in ids:
            entry = self._map.get((scope, id_))
            if entry is not None and entry.status in (Status.CLEAN, Status.REMOVED):
                del self._map[(scope, id_)]
                evicted.append(id_)
        return evicted

    # -- Unit of work API ------------------------------------------------------------------

    def values(self) -> Iterable[Entry]:
        return self._map.values()

    def clear(self) -> None:
        self._map.clear()

    def pull_recorded_events(self) -> list[RecordedEvent]:
        """Collect (and clear) the events of every tracked aggregate, in order.

        Order guarantee: each aggregate's events keep the order in which they
        were recorded, always. Across aggregates the events are merged by
        `occurred_at`, ties going to the aggregate registered first. This is a
        k-way merge, not a sort, so a wall clock that steps backwards can never
        reorder one aggregate's own events.

        Events that carry no `occurred_at` (anything not derived from
        `BaseEvent`) count as the earliest possible time, which leaves them in
        registration order.
        """
        streams = [
            [
                RecordedEvent(event, type(agg).__name__, str(agg.id))
                for event in agg.pull_domain_events()
            ]
            for agg in self._touched_aggregates
        ]
        return list(heapq.merge(*streams, key=lambda r: _occurred_at(r.event)))

    def pull_domain_events(self) -> list[DomainEvent]:
        """Like `pull_recorded_events`, but only the events themselves."""
        return [recorded.event for recorded in self.pull_recorded_events()]

    # -- Private helpers ------------------------------------------------------------------------

    def _ensure_transaction(self, agg: Aggregate) -> None:
        if not self._in_transaction():
            raise UnitOfWorkStateError(
                f"Cannot register {agg.__class__.__name__}({agg.id}) — "
                f"no active transaction. Did you forget `async with uow:`, "
                f"or are you using a repository after its block ended?"
            )

    @property
    def _touched_aggregates(self) -> Iterable[Aggregate]:
        """Every tracked aggregate."""
        return (e.agg for e in self._map.values())
