"""The order in which a unit of work flushes aggregates to the database.

Why this exists
---------------
Aggregates reference each other by id, so their tables are linked by plain
foreign keys and usually have no `relationship()` between them. SQLAlchemy only
orders a flush by relationships: without one it inserts rows in an order of its
own, whatever order the aggregates were added in, and an insert of a child can
reach the database before its parent (a foreign-key violation). So the unit of
work orders the flush itself, from the schema.

The algorithm
-------------
1. Build the dependency graph of the tables from their foreign keys (a table
   depends on the tables it references).
2. Merge tables that depend on each other in a cycle into one group. Each
   group is one unit, and the groups form a directed acyclic graph. (A table
   that references only itself stays a group of one; see "Limitations".)
3. Order the groups topologically, referenced tables first.
4. Flush in three phases, each phase one `session.flush()` per group that has
   work in it:

       inserts  (parents first)  ->  updates (parents first)  ->  deletes (children first)

   Rows of the same group are flushed together, in registration order. A group
   with a foreign-key cycle is flushed in one go and left to SQLAlchemy and the
   schema: declare the constraints `DEFERRABLE INITIALLY DEFERRED`, or give the
   mappers `relationship(post_update=True)` and assign the relationship
   attribute. A `relationship()` only helps if the mapper assigns the
   *relationship attribute*; copying an id into the foreign-key column, which
   id-based mappers do, is invisible to it.

Why inserts, updates, deletes
-----------------------------
It is the order that keeps foreign keys valid in the common cases: a child can
be re-pointed to a new parent (insert, then update) before the old parent is
deleted. It is the same order SQLAlchemy and Hibernate use.

Overriding the order
--------------------
`AlchemyUnitOfWork.flush_order` lists ORM classes, parents first. Listed
classes are flushed first, in that order (deletes in reverse), then everything
else in dependency order. Use it for a dependency the schema cannot express.
It is your responsibility to list every class involved.

Limitations (by design)
-----------------------
* **Deletes first is NOT implemented.** Some transactions need the opposite
  order for one case: replacing a row that holds a unique value by deleting it
  and inserting a new row with the same value (delete, then insert). With
  inserts first that insert hits the unique constraint, and it surfaces as
  `DuplicateError`. The two orders conflict (re-pointing a child before
  deleting its old parent needs inserts and updates first), so a transaction
  either replaces a unique value or re-points references, never both, and
  replacing is not supported. An implementation would run deletes of the
  tables involved in unique replacements first, then the usual three phases;
  it needs a way to name those tables (a per-aggregate opt-in).
* **Rows of one table are not ordered by dependency.** A table that references
  itself (a tree stored as aggregates) gets all its inserts in one flush, as a
  multi-row statement, which the database checks at the end of the statement,
  so inserts rarely fail (no ordering is guaranteed, though). Deletes are the
  real problem: they go out one statement per row in primary-key order, which
  violates the constraint when a parent's key sorts before its child's. Use
  `ON DELETE CASCADE`, or a `relationship()` with `remote_side`.
* The order follows foreign keys. A dependency with no foreign key behind it
  needs `flush_order`.
"""

from collections.abc import Callable, Sequence
from graphlib import TopologicalSorter
from typing import Any
from weakref import WeakKeyDictionary

from sqlalchemy import MetaData, Table, inspect

# metadata -> (number of tables when computed, table -> group index). The count
# invalidates the entry if tables are added to the metadata later.
_GROUP_CACHE: WeakKeyDictionary[MetaData, tuple[int, dict[Table, int]]] = (
    WeakKeyDictionary()
)


def table_groups(metadata: MetaData) -> dict[Table, int]:
    """Map every table to the index of its dependency group.

    Tables in a foreign-key cycle share an index. A table's index is greater
    than the indexes of the tables it references, otherwise indexes follow a
    deterministic topological order. Cached per metadata.
    """
    tables = list(metadata.tables.values())
    cached = _GROUP_CACHE.get(metadata)
    if cached is not None and cached[0] == len(tables):
        return cached[1]
    groups = _compute_groups(tables)
    _GROUP_CACHE[metadata] = (len(tables), groups)
    return groups


def _compute_groups(tables: list[Table]) -> dict[Table, int]:
    dependencies = _dependencies(tables)
    components = _components(dependencies)
    owner = {table: index for index, group in enumerate(components) for table in group}
    graph = {
        index: {owner[parent] for table in group for parent in dependencies[table]}
        - {index}
        for index, group in enumerate(components)
    }
    rank = {
        component: position
        for position, component in enumerate(TopologicalSorter(graph).static_order())
    }
    return {table: rank[owner[table]] for table in tables}


def _dependencies(tables: list[Table]) -> dict[Table, set[Table]]:
    """For each table, the other tables its foreign keys reference."""
    dependencies: dict[Table, set[Table]] = {table: set() for table in tables}
    for table in tables:
        for constraint in table.foreign_key_constraints:
            parent = constraint.referred_table
            if parent is not table and parent in dependencies:
                dependencies[table].add(parent)
    return dependencies


def _reachable(dependencies: dict[Table, set[Table]]) -> dict[Table, set[Table]]:
    """For each table, every table it depends on, directly or indirectly."""
    reachable: dict[Table, set[Table]] = {}
    for start in dependencies:
        seen: set[Table] = set()
        stack = [start]
        while stack:
            for parent in dependencies[stack.pop()]:
                if parent not in seen:
                    seen.add(parent)
                    stack.append(parent)
        reachable[start] = seen
    return reachable


def _components(dependencies: dict[Table, set[Table]]) -> list[frozenset[Table]]:
    """Groups of mutually dependent tables (single tables when there is no cycle)."""
    reachable = _reachable(dependencies)
    components: list[frozenset[Table]] = []
    placed: set[Table] = set()
    for table in sorted(dependencies, key=lambda t: t.key):  # deterministic
        if table in placed:
            continue
        members = {table} | {
            other for other in reachable[table] if table in reachable[other]
        }
        placed |= members
        components.append(frozenset(members))
    return components


class FlushOrder:
    """Decides which stored objects are flushed before which.

    Args:
        explicit: ORM classes to flush first, in this order (see the module
            docs). Empty means "purely by foreign-key dependency".
    """

    def __init__(self, explicit: Sequence[type[Any]] = ()) -> None:
        self._explicit = tuple(explicit)

    def key(self, orm: object) -> tuple[int, int]:
        """Sort key of an object: smaller is flushed earlier (inserts, updates)."""
        for position, cls in enumerate(self._explicit):
            if isinstance(orm, cls):
                return (0, position)
        return (1, self._group_of(orm))

    @staticmethod
    def _group_of(orm: object) -> int:
        """The dependency group of the object's table.

        For table inheritance the object spans several tables; the most
        dependent one decides, because its table references the others.
        """
        mapper = inspect(type(orm))
        groups = table_groups(mapper.tables[0].metadata)
        return max(
            (groups[table] for table in mapper.tables if table in groups), default=0
        )

    def groups[T](
        self,
        items: Sequence[T],
        orm_of: Callable[[T], object],
        *,
        reverse: bool = False,
    ) -> list[list[T]]:
        """Split items into flush groups, in flush order.

        Within a group items keep their given (registration) order.

        Args:
            items: What to flush.
            orm_of: Returns the stored object an item is flushed through.
            reverse: Children first, for deletes.
        """
        buckets: dict[tuple[int, int], list[T]] = {}
        for item in items:
            buckets.setdefault(self.key(orm_of(item)), []).append(item)
        return [buckets[key] for key in sorted(buckets, reverse=reverse)]
