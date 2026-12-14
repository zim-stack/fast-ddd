<!-- docs-test: uses tutorial -->
# Map an aggregate to an ORM class

A repository needs a **mapper** to translate between your aggregate and its ORM
class. This guide shows the three ways to get one, and how to choose.

| Your aggregate | Use |
|---|---|
| Fields map one-to-one to the columns of **one** table, no inner entities | A **derived mapper** (nothing to write) |
| Has inner entities, several tables, or values spread over several columns | A **hand-written mapper** |
| A base class whose subclasses are stored in the same hierarchy of tables | A **polymorphic mapper** that dispatches to one mapper per subclass |

The examples add to the project from the [tutorial](../tutorial/index.md).

## Use a derived mapper for a flat aggregate

If you do not set `mapper_cls`, the repository derives a mapper from the aggregate
and its ORM class: every snapshot field is copied to the column of the same name.
This `Coupon` has no inner entities, and its code is a value object:

```python title="shop/infrastructure/coupons.py"
from dataclasses import dataclass
from functools import cached_property
from uuid import UUID

from sqlalchemy import String
from sqlalchemy.orm import Mapped, mapped_column

from {{ import_name }}.domain.aggregate import Aggregate
from {{ import_name }}.domain.flavors.dataclass_models import (
    DataclassSnapshot,
    DataclassState,
)
from {{ import_name }}.infrastructure.persistence.sqlalchemy.alchemy_repository import (
    AlchemyRepository,
)
from {{ import_name }}.infrastructure.persistence.sqlalchemy.alchemy_uow import (
    AlchemyUnitOfWork,
)
from {{ import_name }}.infrastructure.persistence.sqlalchemy.orm import (
    UuidPrimaryKey,
    VersionedMixin,
)
from {{ import_name }}.infrastructure.persistence.sqlalchemy.types import value_object_type

from shop.infrastructure.orm import Base


@dataclass(frozen=True)
class CouponCode:
    value: str


@dataclass(kw_only=True)
class CouponState(DataclassState[UUID]):
    code: CouponCode
    percent_off: int
    active: bool = True


@dataclass(frozen=True, kw_only=True)
class CouponSnapshot(DataclassSnapshot[UUID]):
    code: CouponCode
    percent_off: int
    active: bool = True


class Coupon(Aggregate[UUID, CouponSnapshot, CouponState]):
    def deactivate(self) -> None:
        self._state.active = False


class CouponORM(UuidPrimaryKey, VersionedMixin, Base):
    __tablename__ = "coupons"

    code: Mapped[CouponCode] = mapped_column(
        value_object_type(CouponCode, String(32)), unique=True
    )
    percent_off: Mapped[int]
    active: Mapped[bool]


class CouponRepository(AlchemyRepository[Coupon, CouponORM]):
    pass  # no mapper_cls: a flat mapper is derived


class CouponUow(AlchemyUnitOfWork):
    @cached_property
    def coupons(self) -> CouponRepository:
        return CouponRepository(self)
```

The derived mapper follows these rules:

- Every snapshot field needs a column **of the same name**, or an entry in
  `field_map` (below).
- A field that holds a **value object or a container** (`tuple`, `list`, `dict`,
  ...) needs a column whose type converts it, a SQLAlchemy `TypeDecorator`. For a
  value object with a single field, `value_object_type(CouponCode, String(32))`
  builds one.
- **Relationships and composite attributes are rejected.** That is the line where a
  hand-written mapper starts.
- A column with no snapshot field must be nullable or have a default, otherwise an
  insert could not fill it. The `version` column and a polymorphic discriminator
  are exempt.

Use it like any repository:

```python title="tests/test_coupons.py"
from uuid import uuid4

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from {{ import_name }}.infrastructure.persistence.sqlalchemy.alchemy_uow import AlchemyUowFactory

from shop.infrastructure.coupons import (
    Coupon,
    CouponCode,
    CouponRepository,
    CouponSnapshot,
    CouponUow,
)


async def test_a_flat_aggregate_needs_no_mapper(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    CouponRepository.validate()  # fail at start-up, not at the first request
    uows = AlchemyUowFactory(CouponUow, session_factory)
    coupon = Coupon(
        CouponSnapshot(id=uuid4(), code=CouponCode("SPRING"), percent_off=10)
    )
    async with uows() as uow:
        uow.coupons.add(coupon)

    async with uows() as uow:
        stored = await uow.coupons.get_by_id(coupon.id)
        assert stored is not None and stored.to_snapshot().code == CouponCode("SPRING")
        stored.deactivate()

    async with uows() as uow:
        stored = await uow.coupons.get_by_id(coupon.id)
        assert stored is not None and stored.to_snapshot().active is False
```

### Check the mapping when the application starts

Rules are checked the first time the mapper is used, not when the class is
defined (SQLAlchemy configures all models together, which is only possible once
they are all imported). Call `validate()` at start-up so a mismatch fails there
and not at the first request:

```text
BadMapper cannot map Coupon to BadCouponORM:
  - snapshot field 'percent_off' has no column 'percent_off' on BadCouponORM (add it, or use field_map)
Write an AggregateMapper by hand for aggregates that are not flat.
```

### Rename a column with `field_map`

When a column name differs from the snapshot field, say so with `field_map`, which
maps *snapshot field name* to *attribute name on the ORM class*:

```python title="shop/infrastructure/promos.py"
from sqlalchemy import String
from sqlalchemy.orm import Mapped, mapped_column

from {{ import_name }}.infrastructure.persistence.sqlalchemy.mapper import FlatAggregateMapper
from {{ import_name }}.infrastructure.persistence.sqlalchemy.orm import (
    UuidPrimaryKey,
    VersionedMixin,
)
from {{ import_name }}.infrastructure.persistence.sqlalchemy.types import value_object_type

from shop.infrastructure.coupons import Coupon, CouponCode
from shop.infrastructure.orm import Base


class PromoORM(UuidPrimaryKey, VersionedMixin, Base):
    __tablename__ = "promos"

    code: Mapped[CouponCode] = mapped_column(value_object_type(CouponCode, String(32)))
    discount_percent: Mapped[int]  # the aggregate calls this `percent_off`
    active: Mapped[bool]


class PromoMapper(FlatAggregateMapper[Coupon, PromoORM]):
    field_map = {"percent_off": "discount_percent"}
```

```python title="tests/test_promos.py"
from uuid import uuid4

from {{ import_name }}.infrastructure.persistence.testing import assert_mapper_round_trip

from shop.infrastructure.coupons import Coupon, CouponCode, CouponSnapshot
from shop.infrastructure.promos import PromoMapper


def test_a_renamed_column_round_trips() -> None:
    coupon = Coupon(CouponSnapshot(id=uuid4(), code=CouponCode("X"), percent_off=5))

    assert_mapper_round_trip(PromoMapper(), coupon)
```

Give the repository this mapper with `mapper_cls = PromoMapper`.

## Write a mapper by hand

As soon as the aggregate has inner entities, several tables, or a value spread over
several columns, write an `AggregateMapper` yourself. The
[tutorial](../tutorial/persistence-mapping.md) builds one for the `Order` with its
lines. The rules to keep in mind:

- **Read** through a snapshot and the aggregate's constructor; **write** from
  `aggregate.to_snapshot()`. Never touch the aggregate's private state.
- `agg_to_orm` creates a **new** row with its children.
  `update_orm_from_agg` changes an **existing** row in place, and creates, updates
  and removes child rows as needed.
- In an update, **copy every field of a child that survives**, not only the ones
  that usually change: identifiers of inner entities can be reused.
- Test it with `assert_mapper_round_trip`.

## Map a family of aggregates with a polymorphic mapper

When an abstract base aggregate has several concrete subclasses stored in related
tables, keep **one mapper per concrete subclass** and add a thin
`PolymorphicMapper` that picks the right one. The aggregates:

```python title="shop/infrastructure/notifications.py"
from dataclasses import dataclass
from functools import cached_property
from uuid import UUID

from sqlalchemy import ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from {{ import_name }}.domain.aggregate import Aggregate
from {{ import_name }}.domain.flavors.dataclass_models import (
    DataclassSnapshot,
    DataclassState,
)
from {{ import_name }}.infrastructure.persistence.mapper import PolymorphicMapper
from {{ import_name }}.infrastructure.persistence.sqlalchemy.alchemy_repository import (
    AlchemyRepository,
)
from {{ import_name }}.infrastructure.persistence.sqlalchemy.alchemy_uow import (
    AlchemyUnitOfWork,
)
from {{ import_name }}.infrastructure.persistence.sqlalchemy.mapper import FlatAggregateMapper
from {{ import_name }}.infrastructure.persistence.sqlalchemy.orm import (
    UuidPrimaryKey,
    VersionedMixin,
)

from shop.infrastructure.orm import Base


@dataclass(kw_only=True)
class NotificationState(DataclassState[UUID]):
    text: str


@dataclass(frozen=True, kw_only=True)
class NotificationSnapshot(DataclassSnapshot[UUID]):
    text: str


class Notification[M: NotificationSnapshot, S: NotificationState](
    Aggregate[UUID, M, S], abstract=True
):
    def reword(self, text: str) -> None:
        self._state.text = text


@dataclass(kw_only=True)
class EmailState(NotificationState):
    address: str


@dataclass(frozen=True, kw_only=True)
class EmailSnapshot(NotificationSnapshot):
    address: str


class EmailNotification(Notification[EmailSnapshot, EmailState]):
    pass


@dataclass(kw_only=True)
class SmsState(NotificationState):
    phone_number: str


@dataclass(frozen=True, kw_only=True)
class SmsSnapshot(NotificationSnapshot):
    phone_number: str


class SmsNotification(Notification[SmsSnapshot, SmsState]):
    pass


class NotificationORM(UuidPrimaryKey, VersionedMixin, Base):
    __tablename__ = "notifications"

    kind: Mapped[str] = mapped_column(String(20))
    text: Mapped[str] = mapped_column(String(500))
    mapper_extra_args = {"polymorphic_on": "kind", "polymorphic_identity": "notification"}


class EmailNotificationORM(NotificationORM):
    __tablename__ = "email_notifications"

    id: Mapped[UUID] = mapped_column(ForeignKey("notifications.id"), primary_key=True)
    address: Mapped[str] = mapped_column(String(255))
    mapper_extra_args = {"polymorphic_identity": "email", "polymorphic_load": "selectin"}


class SmsNotificationORM(NotificationORM):
    __tablename__ = "sms_notifications"

    id: Mapped[UUID] = mapped_column(ForeignKey("notifications.id"), primary_key=True)
    phone_number: Mapped[str] = mapped_column(String(32))
    mapper_extra_args = {"polymorphic_identity": "sms", "polymorphic_load": "selectin"}


class EmailMapper(FlatAggregateMapper[EmailNotification, EmailNotificationORM]):
    pass


class SmsMapper(FlatAggregateMapper[SmsNotification, SmsNotificationORM]):
    pass


class NotificationMapper(PolymorphicMapper[Notification, NotificationORM]):
    mappers = (EmailMapper, SmsMapper)


class NotificationRepository(AlchemyRepository[Notification, NotificationORM]):
    mapper_cls = NotificationMapper


class NotificationUow(AlchemyUnitOfWork):
    @cached_property
    def notifications(self) -> NotificationRepository:
        return NotificationRepository(self)
```

Four things make this work:

- **One snapshot class per concrete aggregate.** `EmailSnapshot` and `SmsSnapshot`
  extend the base snapshot; the abstract `Notification` declares its type
  parameters and `abstract=True`.
- **`polymorphic_load: "selectin"`** on the subclass ORM classes. In async code the
  subclass columns must be loaded together with the base row, because a lazy load
  would need I/O at an unexpected moment.
- **`mapper_extra_args`** instead of `__mapper_args__`. `VersionedMixin` builds
  `__mapper_args__` for you (it adds the version column) and merges
  `mapper_extra_args` into it. Declaring `__mapper_args__` yourself would replace
  the version setting.
- **`PolymorphicMapper`** only dispatches: by the stored object's class when
  loading, and by the aggregate's class when saving. It checks at import time
  that every listed mapper really handles a subclass of the base.

```python title="tests/test_notifications.py"
from uuid import uuid4

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from {{ import_name }}.infrastructure.persistence.sqlalchemy.alchemy_uow import AlchemyUowFactory

from shop.infrastructure.notifications import (
    EmailNotification,
    EmailSnapshot,
    NotificationUow,
    SmsNotification,
    SmsSnapshot,
)


async def test_each_subclass_comes_back_as_itself(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    uows = AlchemyUowFactory(NotificationUow, session_factory)
    email = EmailNotification(EmailSnapshot(id=uuid4(), text="hi", address="a@b.c"))
    sms = SmsNotification(SmsSnapshot(id=uuid4(), text="yo", phone_number="123"))
    async with uows() as uow:
        uow.notifications.add(email)
        uow.notifications.add(sms)

    async with uows() as uow:
        loaded_email = await uow.notifications.get_by_id(email.id)
        loaded_sms = await uow.notifications.get_by_id(sms.id)
        assert isinstance(loaded_email, EmailNotification)
        assert isinstance(loaded_sms, SmsNotification)
        loaded_sms.reword("hey")

    async with uows() as uow:
        again = await uow.notifications.get_by_id(sms.id)
        assert isinstance(again, SmsNotification) and again.to_snapshot().text == "hey"
```

## See also

- [Persistence](../concepts/persistence.md) for why mappers work on aggregates and
  not on snapshots.
- [Add a field to an aggregate](add-a-field.md) for changing a mapped aggregate.
