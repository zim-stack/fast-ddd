"""Plain-Python stand-ins for ORM rows, with hand-written mappers.

Used by the backend-agnostic tests so they need no database.
"""

from datetime import datetime
from uuid import UUID

from fast_ddd.infrastructure.persistence.mapper import (
    AggregateMapper,
    PolymorphicMapper,
)

from .domain_models import (
    Candidate,
    CandidateSnapshot,
    Invoice,
    InvoiceSnapshot,
    LineSnapshot,
    Order,
    OrderSnapshot,
    Recruiter,
    RecruiterSnapshot,
    Token,
    TokenSnapshot,
    User,
)


class TokenRow:
    def __init__(self, id: UUID, user_id: UUID, token: str, expires_at: datetime):
        self.id, self.user_id, self.token, self.expires_at = (
            id,
            user_id,
            token,
            expires_at,
        )


class TokenMapper(AggregateMapper[Token, TokenRow]):
    def orm_to_agg(self, orm: TokenRow) -> Token:
        return Token(
            TokenSnapshot(
                id=orm.id,
                user_id=orm.user_id,
                token=orm.token,
                expires_at=orm.expires_at,
            )
        )

    def agg_to_orm(self, agg: Token) -> TokenRow:
        s = agg.to_snapshot()
        return TokenRow(s.id, s.user_id, s.token, s.expires_at)

    def update_orm_from_agg(self, orm: TokenRow, agg: Token) -> None:
        s = agg.to_snapshot()
        orm.user_id, orm.token, orm.expires_at = s.user_id, s.token, s.expires_at


class LineRow:
    def __init__(self, id: int, sku: str, quantity: int):
        self.id, self.sku, self.quantity = id, sku, quantity


class OrderRow:
    def __init__(self, id: int, customer: str, lines: list[LineRow] | None = None):
        self.id, self.customer, self.lines = id, customer, lines or []


class OrderMapper(AggregateMapper[Order, OrderRow]):
    def orm_to_agg(self, orm: OrderRow) -> Order:
        lines = tuple(
            LineSnapshot(id=l.id, sku=l.sku, quantity=l.quantity) for l in orm.lines
        )
        return Order(OrderSnapshot(id=orm.id, customer=orm.customer, lines=lines))

    def agg_to_orm(self, agg: Order) -> OrderRow:
        s = agg.to_snapshot()
        return OrderRow(
            s.id, s.customer, [LineRow(l.id, l.sku, l.quantity) for l in s.lines]
        )

    def update_orm_from_agg(self, orm: OrderRow, agg: Order) -> None:
        s = agg.to_snapshot()
        orm.customer = s.customer
        by_id = {l.id: l for l in orm.lines}
        seen = set()
        for line in s.lines:  # create or update children, then drop the missing ones
            seen.add(line.id)
            if (row := by_id.get(line.id)) is not None:
                row.sku, row.quantity = line.sku, line.quantity
            else:
                orm.lines.append(LineRow(line.id, line.sku, line.quantity))
        orm.lines[:] = [l for l in orm.lines if l.id in seen]


class InvoiceRow:
    def __init__(self, id: int, number: str):
        self.id, self.number = id, number


class InvoiceMapper(AggregateMapper[Invoice, InvoiceRow]):
    def orm_to_agg(self, orm: InvoiceRow) -> Invoice:
        return Invoice(InvoiceSnapshot(id=orm.id, number=orm.number))

    def agg_to_orm(self, agg: Invoice) -> InvoiceRow:
        return InvoiceRow(agg.id, agg.to_snapshot().number)

    def update_orm_from_agg(self, orm: InvoiceRow, agg: Invoice) -> None:
        orm.number = agg.to_snapshot().number


class UserRow:
    def __init__(self, id: UUID, name: str):
        self.id, self.name = id, name


class CandidateRow(UserRow):
    def __init__(self, id: UUID, name: str, resume_url: str | None = None):
        super().__init__(id, name)
        self.resume_url = resume_url


class RecruiterRow(UserRow):
    def __init__(self, id: UUID, name: str, company: str = ""):
        super().__init__(id, name)
        self.company = company


class CandidateMapper(AggregateMapper[Candidate, CandidateRow]):
    def orm_to_agg(self, orm: CandidateRow) -> Candidate:
        return Candidate(
            CandidateSnapshot(id=orm.id, name=orm.name, resume_url=orm.resume_url)
        )

    def agg_to_orm(self, agg: Candidate) -> CandidateRow:
        s = agg.to_snapshot()
        return CandidateRow(s.id, s.name, s.resume_url)

    def update_orm_from_agg(self, orm: CandidateRow, agg: Candidate) -> None:
        s = agg.to_snapshot()
        orm.name, orm.resume_url = s.name, s.resume_url


class RecruiterMapper(AggregateMapper[Recruiter, RecruiterRow]):
    def orm_to_agg(self, orm: RecruiterRow) -> Recruiter:
        return Recruiter(
            RecruiterSnapshot(id=orm.id, name=orm.name, company=orm.company)
        )

    def agg_to_orm(self, agg: Recruiter) -> RecruiterRow:
        s = agg.to_snapshot()
        return RecruiterRow(s.id, s.name, s.company)

    def update_orm_from_agg(self, orm: RecruiterRow, agg: Recruiter) -> None:
        s = agg.to_snapshot()
        orm.name, orm.company = s.name, s.company


class UserMapper(PolymorphicMapper[User, UserRow]):
    mappers = (CandidateMapper, RecruiterMapper)
