<!-- 
addresses "add a field touches many places" tradeoff
short, task-focused recipe
-->

<!-- docs-test: uses tutorial -->
# Add a field to an aggregate

You want an aggregate to remember one more thing, for example a free-text note on
an order. A new field touches five places, always in the same order: the domain,
the table, the mapper, the database itself, and the tests.

The examples use the `Order` from the [tutorial](../tutorial/index.md). Each block
is a diff against the finished tutorial project.

## 1. Add the field to the domain

Add the field to **both** the state and the snapshot, expose it, and give it a
command if the business can change it. Give it a **default** so that every place
that builds a snapshot without it keeps working.

```diff title="shop/domain/order.py"
--- a/shop/domain/order.py
+++ b/shop/domain/order.py
@@ -93,6 +93,7 @@
     currency: str = "EUR"
     status: OrderStatus = OrderStatus.DRAFT
     lines: list[OrderLine] = field(default_factory=list)
+    note: str = ""
 
 
 @dataclass(frozen=True, kw_only=True)
@@ -101,6 +102,7 @@
     currency: str = "EUR"
     status: OrderStatus = OrderStatus.DRAFT
     lines: tuple[OrderLineSnapshot, ...] = ()
+    note: str = ""
 
 
 @dataclass(frozen=True, kw_only=True)
@@ -135,6 +137,10 @@
         return tuple(self._state.lines)
 
     @property
+    def note(self) -> str:
+        return self._state.note
+
+    @property
     def total(self) -> Money:
         total = Money(0, self._state.currency)
         for line in self._state.lines:
@@ -156,6 +162,10 @@
         self._state.lines.append(line)
         return line
 
+    def set_note(self, note: str) -> None:
+        self._ensure_draft()
+        self._state.note = note
+
     def remove_line(self, line_no: int) -> None:
         self._ensure_draft()
         remaining = [line for line in self._state.lines if line.id != line_no]
```

Anything that changes state goes through a method on the aggregate, so rules such
as "only a draft can change" (`_ensure_draft`) apply to the new field too.

## 2. Add the column

```diff title="shop/infrastructure/orm.py"
--- a/shop/infrastructure/orm.py
+++ b/shop/infrastructure/orm.py
@@ -20,6 +20,7 @@
     customer_id: Mapped[UUID]
     currency: Mapped[str] = mapped_column(String(3))
     status: Mapped[str] = mapped_column(String(20))
+    note: Mapped[str] = mapped_column(String(500), default="", server_default="")
     lines: Mapped[list["OrderLineORM"]] = relationship(
         back_populates="order",
         cascade="all, delete-orphan",
```

Give the column both a Python-side `default` (for new rows built by the ORM) and a
`server_default` (for rows that already exist, see step 4).

## 3. Teach the mapper

A hand-written mapper has three places to touch: reading the row, building a new
row, and updating an existing one.

```diff title="shop/infrastructure/mappers.py"
--- a/shop/infrastructure/mappers.py
+++ b/shop/infrastructure/mappers.py
@@ -27,6 +27,7 @@
                 customer_id=orm.customer_id,
                 currency=orm.currency,
                 status=OrderStatus(orm.status),
+                note=orm.note,
                 lines=lines,
             )
         )
@@ -38,6 +39,7 @@
             customer_id=snapshot.customer_id,
             currency=snapshot.currency,
             status=snapshot.status.value,
+            note=snapshot.note,
             lines=[
                 OrderLineORM(
                     line_no=line.id,
@@ -52,6 +54,7 @@
     def update_orm_from_agg(self, orm: OrderORM, agg: Order) -> None:
         snapshot = agg.to_snapshot()
         orm.status = snapshot.status.value
+        orm.note = snapshot.note
 
         stored = {line.line_no: line for line in orm.lines}
         wanted = {line.id: line for line in snapshot.lines}
```

!!! tip "Derived mappers need no change"
    An aggregate that uses the derived `FlatAggregateMapper` needs nothing here:
    it copies every snapshot field to the column of the same name. A snapshot
    field with no matching column is reported when the mapper is first used.

## 4. Change the database

The ORM does not alter existing tables. Add the column with your migration tool,
and give it a **server default** so that the rows already in the table get a
value. With Alembic that is:

<!-- docs-test: skip -->
```python
op.add_column(
    "orders",
    sa.Column("note", sa.String(500), nullable=False, server_default=""),
)
```

If you use `metadata.create_all()` (tests, prototypes), new tables pick the column
up automatically.

## 5. Test it

```python title="tests/test_note.py"
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from fast_ddd.infrastructure.persistence.sqlalchemy.alchemy_uow import AlchemyUowFactory
from fast_ddd.infrastructure.persistence.testing import assert_mapper_round_trip

from shop.domain.order import Order, OrderError
from shop.infrastructure.mappers import OrderMapper
from shop.infrastructure.uow import AlchemyShopUow


def test_a_draft_order_can_carry_a_note() -> None:
    order = Order.create(customer_id=uuid4())

    order.set_note("leave at the door")

    assert order.note == "leave at the door"
    assert order.to_snapshot().note == "leave at the door"


def test_the_mapper_keeps_the_note() -> None:
    order = Order.create(customer_id=uuid4())
    order.set_note("leave at the door")

    assert_mapper_round_trip(OrderMapper(), order)


async def test_the_note_is_stored(session_factory: async_sessionmaker[AsyncSession]) -> None:
    uows = AlchemyUowFactory(AlchemyShopUow, session_factory)
    order = Order.create(customer_id=uuid4())
    async with uows() as uow:
        uow.orders.add(order)

    async with uows() as uow:
        stored = await uow.orders.get_by_id(order.id)
        assert stored is not None
        stored.set_note("ring twice")  # a change to the new field alone is detected

    async with uows() as uow:
        stored = await uow.orders.get_by_id(order.id)
        assert stored is not None and stored.note == "ring twice"
```

The last test is the important one: it changes **only** the new field and checks
that the change is stored. If you forgot step 3's `update_orm_from_agg` line, the
aggregate would change in memory and the database would never hear about it, and
this test would fail.

## See also

- [Map an aggregate to an ORM class](map-aggregate-to-orm.md) for other ways to
  write the mapper.
- [Persistence](../concepts/persistence.md) for why the mapper is the only place
  that knows both sides.
