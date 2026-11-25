"""A small e-commerce domain shared by the persistence tests (dataclass flavor).

* `Token`: a flat aggregate with a UUID id (the trivial case).
* `Order`: an aggregate with inner `Line` entities, an int id, an invariant and
  a domain event.
* `Invoice`: another int-id aggregate, to prove ids do not collide across types.
* `User` / `Candidate` / `Recruiter`: a polymorphic hierarchy.
"""

from dataclasses import dataclass, field
from datetime import datetime
from uuid import UUID

from fast_ddd.domain.aggregate import Aggregate
from fast_ddd.domain.entity import Entity
from fast_ddd.domain.events import DomainEvent
from fast_ddd.domain.flavors.dataclass_models import DataclassSnapshot, DataclassState


class InvariantViolation(ValueError):
    pass


# --- Token (flat) ------------------------------------------------------------------


@dataclass(kw_only=True)
class TokenState(DataclassState[UUID]):
    user_id: UUID
    token: str
    expires_at: datetime


@dataclass(frozen=True, kw_only=True)
class TokenSnapshot(DataclassSnapshot[UUID]):
    user_id: UUID
    token: str
    expires_at: datetime


@dataclass(frozen=True)
class TokenRotated(DomainEvent):
    token_id: UUID


class Token(Aggregate[UUID, TokenSnapshot, TokenState]):
    def rotate(self, new_token: str) -> None:
        self._state.token = new_token
        self.record_event(TokenRotated(token_id=self.id))


# --- Order (nested) --------------------------------------------------------------------


@dataclass(kw_only=True)
class LineState(DataclassState[int]):
    sku: str
    quantity: int


@dataclass(frozen=True, kw_only=True)
class LineSnapshot(DataclassSnapshot[int]):
    sku: str
    quantity: int


class Line(Entity[int, LineSnapshot, LineState]):
    def change_quantity(self, quantity: int) -> None:
        self._state.quantity = quantity


@dataclass(kw_only=True)
class OrderState(DataclassState[int]):
    customer: str
    lines: list[Line] = field(default_factory=list)


@dataclass(frozen=True, kw_only=True)
class OrderSnapshot(DataclassSnapshot[int]):
    customer: str
    lines: tuple[LineSnapshot, ...] = ()


@dataclass(frozen=True)
class OrderRenamed(DomainEvent):
    order_id: int


class Order(Aggregate[int, OrderSnapshot, OrderState]):
    def rename(self, customer: str) -> None:
        self._state.customer = customer
        self.record_event(OrderRenamed(order_id=self.id))

    def add_line(self, sku: str, quantity: int = 1) -> Line:
        line_no = max((line.id for line in self._state.lines), default=0) + 1
        line = Line(LineSnapshot(id=line_no, sku=sku, quantity=quantity))
        self._state.lines.append(line)
        return line

    def remove_line(self, line_no: int) -> None:
        self._state.lines = [l for l in self._state.lines if l.id != line_no]

    @property
    def lines(self) -> tuple[Line, ...]:
        return tuple(self._state.lines)

    def validate_invariants(self) -> None:
        if not self._state.customer:
            raise InvariantViolation("an order needs a customer")


# --- Invoice (second int-id aggregate) ---------------------------------------------------


@dataclass(kw_only=True)
class InvoiceState(DataclassState[int]):
    number: str


@dataclass(frozen=True, kw_only=True)
class InvoiceSnapshot(DataclassSnapshot[int]):
    number: str


class Invoice(Aggregate[int, InvoiceSnapshot, InvoiceState]):
    pass


# --- Users (polymorphic) -------------------------------------------------------------------


@dataclass(kw_only=True)
class UserState(DataclassState[UUID]):
    name: str


@dataclass(frozen=True, kw_only=True)
class UserSnapshot(DataclassSnapshot[UUID]):
    name: str


class User[M: UserSnapshot, S: UserState](Aggregate[UUID, M, S], abstract=True):
    def rename(self, name: str) -> None:
        self._state.name = name


@dataclass(kw_only=True)
class CandidateState(UserState):
    resume_url: str | None = None


@dataclass(frozen=True, kw_only=True)
class CandidateSnapshot(UserSnapshot):
    resume_url: str | None = None


class Candidate(User[CandidateSnapshot, CandidateState]):
    pass


@dataclass(kw_only=True)
class RecruiterState(UserState):
    company: str = ""


@dataclass(frozen=True, kw_only=True)
class RecruiterSnapshot(UserSnapshot):
    company: str = ""


class Recruiter(User[RecruiterSnapshot, RecruiterState]):
    pass
