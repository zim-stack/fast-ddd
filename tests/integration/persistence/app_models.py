"""The application schema for integration tests: tokens, orders, users, outbox.

It reuses the aggregates, ORM models and repositories of the unit tests and adds
an outbox table and a concrete unit of work around them.
"""

from dataclasses import dataclass
from datetime import datetime
from functools import cached_property
from typing import ClassVar
from uuid import uuid4

from fast_ddd.application.ports.outbox import IntegrationEvent, IntegrationEventMapper
from fast_ddd.domain.events import DomainEvent
from fast_ddd.infrastructure.persistence.sqlalchemy.alchemy_uow import AlchemyUnitOfWork
from fast_ddd.infrastructure.persistence.sqlalchemy.outbox import OutboxMixin
from tests.unit.infrastructure.persistence.domain_models import (
    Order,
    OrderSnapshot,
    Token,
    TokenSnapshot,
)
from tests.unit.infrastructure.persistence.sqlalchemy.models import (
    Base,
    InvoiceRepository,
    OrderRepository,
    ReceiptRepository,
    TokenRepository,
    UserRepository,
)


class OutboxORM(OutboxMixin, Base):
    __tablename__ = "outbox_records"


@dataclass(frozen=True, kw_only=True)
class OrderPlaced(DomainEvent):
    order_id: int


@dataclass(frozen=True, kw_only=True)
class OrderNoted(DomainEvent):
    """An internal event: it never leaves the service."""

    note: str = ""


@dataclass(frozen=True, kw_only=True)
class OrderPlacedV1:
    """The published contract for `OrderPlaced`."""

    order_id: int
    event_type: str = "order.placed.v1"


class PlacedMapper(IntegrationEventMapper):
    def to_integration_event(self, event: DomainEvent) -> IntegrationEvent | None:
        if isinstance(event, OrderPlaced):
            return OrderPlacedV1(order_id=event.order_id)
        return None


class AppUow(AlchemyUnitOfWork):
    """Unit of work over the application schema, with the outbox switched on."""

    outbox_orm_cls: ClassVar[type[OutboxORM] | None] = OutboxORM

    @cached_property
    def tokens(self) -> TokenRepository:
        return TokenRepository(self)

    @cached_property
    def orders(self) -> OrderRepository:
        return OrderRepository(self)

    @cached_property
    def invoices(self) -> InvoiceRepository:
        return InvoiceRepository(self)

    @cached_property
    def users(self) -> UserRepository:
        return UserRepository(self)

    @cached_property
    def receipts(self) -> ReceiptRepository:
        return ReceiptRepository(self)


def make_order(id_: int = 1, customer: str = "ann") -> Order:
    return Order(OrderSnapshot(id=id_, customer=customer))


def make_token(token: str = "secret") -> Token:
    return Token(
        TokenSnapshot(
            id=uuid4(),
            user_id=uuid4(),
            token=token,
            expires_at=datetime(2031, 1, 1),
        )
    )
