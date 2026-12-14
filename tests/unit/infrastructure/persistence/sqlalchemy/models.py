"""SQLAlchemy models, mappers and repositories for the persistence tests.

Covers the shapes the library has to support:

* `TokenORM`: flat, UUID id, ORM-only columns with defaults.
* `OrderORM` + `LineORM`: an aggregate stored in two tables, int id.
* `InvoiceORM`: a second int-id table, to prove ids do not collide.
* `UserORM` / `CandidateORM` / `RecruiterORM`: joined table inheritance.
* `ReceiptORM`: a value-object id stored through a TypeDecorator.
"""

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, ForeignKey, MetaData, String, Uuid, func
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    mapped_column,
    relationship,
    selectinload,
)

from fast_ddd.domain.aggregate import Aggregate
from fast_ddd.domain.flavors.dataclass_models import DataclassSnapshot, DataclassState
from fast_ddd.infrastructure.persistence.mapper import (
    AggregateMapper,
    PolymorphicMapper,
)
from fast_ddd.infrastructure.persistence.sqlalchemy.alchemy_repository import (
    AlchemyRepository,
)
from fast_ddd.infrastructure.persistence.sqlalchemy.mapper import FlatAggregateMapper
from fast_ddd.infrastructure.persistence.sqlalchemy.orm import (
    NAMING_CONVENTION,
    IntPrimaryKey,
    UuidPrimaryKey,
    VersionedMixin,
)
from fast_ddd.infrastructure.persistence.sqlalchemy.types import value_object_type

from ..domain_models import (
    Candidate,
    Invoice,
    LineSnapshot,
    Order,
    OrderSnapshot,
    Recruiter,
    Token,
    User,
)
from ..domain_models import Invoice as InvoiceAgg  # noqa: F401


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


# --- stored classes ---------------------------------------------------------------------------


class TokenORM(UuidPrimaryKey, VersionedMixin, Base):
    __tablename__ = "tokens"

    user_id: Mapped[UUID] = mapped_column(Uuid())
    token: Mapped[str] = mapped_column(String(128), unique=True)
    # SQLite does not keep time zones, so the tests use naive datetimes.
    expires_at: Mapped[datetime] = mapped_column(DateTime())
    created_at: Mapped[datetime] = mapped_column(  # ORM-only: not part of the aggregate
        DateTime(), default=datetime.now, server_default=func.now()
    )


class LineORM(Base):
    __tablename__ = "order_lines"

    order_id: Mapped[int] = mapped_column(
        ForeignKey("orders.id", ondelete="CASCADE"), primary_key=True
    )
    id: Mapped[int] = mapped_column(
        primary_key=True, autoincrement=False
    )  # line number
    sku: Mapped[str] = mapped_column(String(64))
    quantity: Mapped[int]


class OrderORM(IntPrimaryKey, VersionedMixin, Base):
    __tablename__ = "orders"

    customer: Mapped[str] = mapped_column(String(64))
    lines: Mapped[list[LineORM]] = relationship(
        cascade="all, delete-orphan",
        passive_deletes=True,  # relies on ON DELETE CASCADE
        lazy="raise",  # no implicit I/O: repositories must say what to load
        order_by=LineORM.id,
    )


class InvoiceORM(IntPrimaryKey, VersionedMixin, Base):
    __tablename__ = "invoices"

    number: Mapped[str] = mapped_column(String(32))


class UserORM(UuidPrimaryKey, VersionedMixin, Base):
    __tablename__ = "users"

    kind: Mapped[str] = mapped_column(String(20))
    name: Mapped[str] = mapped_column(String(64))
    mapper_extra_args = {"polymorphic_on": "kind", "polymorphic_identity": "user"}


class CandidateORM(UserORM):
    __tablename__ = "candidates"

    id: Mapped[UUID] = mapped_column(ForeignKey("users.id"), primary_key=True)
    resume_url: Mapped[str | None] = mapped_column(String(255))
    # selectin: subclass columns are loaded with the base row, which async code needs
    mapper_extra_args = {
        "polymorphic_identity": "candidate",
        "polymorphic_load": "selectin",
    }


class RecruiterORM(UserORM):
    __tablename__ = "recruiters"

    id: Mapped[UUID] = mapped_column(ForeignKey("users.id"), primary_key=True)
    company: Mapped[str] = mapped_column(String(64))
    mapper_extra_args = {
        "polymorphic_identity": "recruiter",
        "polymorphic_load": "selectin",
    }


@dataclass(frozen=True)
class ReceiptId:
    value: UUID


class ReceiptORM(VersionedMixin, Base):
    __tablename__ = "receipts"

    id: Mapped[ReceiptId] = mapped_column(
        value_object_type(ReceiptId, Uuid()), primary_key=True
    )
    amount: Mapped[int]


# --- a domain aggregate with a value-object id --------------------------------------------------


@dataclass(kw_only=True)
class ReceiptState(DataclassState[ReceiptId]):
    amount: int


@dataclass(frozen=True, kw_only=True)
class ReceiptSnapshot(DataclassSnapshot[ReceiptId]):
    amount: int


class Receipt(Aggregate[ReceiptId, ReceiptSnapshot, ReceiptState]):
    def change_amount(self, amount: int) -> None:
        self._state.amount = amount


# --- mappers ----------------------------------------------------------------------------------------


class TokenMapper(FlatAggregateMapper[Token, TokenORM]):
    pass


class InvoiceMapper(FlatAggregateMapper[Invoice, InvoiceORM]):
    pass


class ReceiptMapper(FlatAggregateMapper[Receipt, ReceiptORM]):
    pass


class CandidateMapper(FlatAggregateMapper[Candidate, CandidateORM]):
    pass


class RecruiterMapper(FlatAggregateMapper[Recruiter, RecruiterORM]):
    pass


class UserMapper(PolymorphicMapper[User, UserORM]):
    mappers = (CandidateMapper, RecruiterMapper)


class OrderMapper(AggregateMapper[Order, OrderORM]):
    """Hand-written: the order owns child rows, so it is not flat."""

    def orm_to_agg(self, orm: OrderORM) -> Order:
        lines = tuple(
            LineSnapshot(id=l.id, sku=l.sku, quantity=l.quantity) for l in orm.lines
        )
        return Order(OrderSnapshot(id=orm.id, customer=orm.customer, lines=lines))

    def agg_to_orm(self, agg: Order) -> OrderORM:
        snapshot = agg.to_snapshot()
        return OrderORM(
            id=snapshot.id,
            customer=snapshot.customer,
            lines=[
                LineORM(id=l.id, sku=l.sku, quantity=l.quantity) for l in snapshot.lines
            ],
        )

    def update_orm_from_agg(self, orm: OrderORM, agg: Order) -> None:
        snapshot = agg.to_snapshot()
        orm.customer = snapshot.customer
        existing = {l.id: l for l in orm.lines}
        seen: set[int] = set()
        for line in snapshot.lines:  # create or update, then drop what is gone
            seen.add(line.id)
            if (row := existing.get(line.id)) is not None:
                row.sku, row.quantity = line.sku, line.quantity
            else:
                orm.lines.append(
                    LineORM(id=line.id, sku=line.sku, quantity=line.quantity)
                )
        for line_id, row in existing.items():
            if line_id not in seen:
                orm.lines.remove(row)


# --- repositories ---------------------------------------------------------------------------------------


class TokenRepository(AlchemyRepository[Token, TokenORM]):
    async def get_by_token(self, token: str) -> Token | None:
        return await self._fetch_one(self._select().where(TokenORM.token == token))

    async def delete_all_for_user(self, user_id: UUID) -> list[UUID]:
        return await self._delete_where(TokenORM.user_id == user_id)

    async def insert_new(self, tokens: list[Token]) -> list[UUID]:
        return await self._insert_if_not_exist(tokens, [TokenORM.token])


class OrderRepository(AlchemyRepository[Order, OrderORM, int]):
    mapper_cls = OrderMapper
    load_options = (selectinload(OrderORM.lines),)

    async def for_customer(self, customer: str) -> list[Order]:
        return await self._fetch_all(
            self._select().where(OrderORM.customer == customer).order_by(OrderORM.id)
        )


class InvoiceRepository(AlchemyRepository[Invoice, InvoiceORM, int]):
    pass


class UserRepository(AlchemyRepository[User, UserORM]):
    mapper_cls = UserMapper


class ReceiptRepository(AlchemyRepository[Receipt, ReceiptORM, ReceiptId]):
    pass
