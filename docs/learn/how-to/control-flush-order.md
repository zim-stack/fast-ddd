<!-- docs-test: uses tutorial -->
# Control the order of writes

When one transaction writes several aggregates, the database may care which row goes
first: a child row cannot be inserted before the parent it references. This guide
explains what the unit of work does by default, and what to do when the default is not
enough.

## What happens by default

Aggregates reference each other **by id**, so their tables are linked by plain foreign
keys and usually have no SQLAlchemy `relationship()` between them. SQLAlchemy only
orders a flush by relationships, so without one it inserts rows in an order of its own,
whatever order you added the aggregates in.

The unit of work orders the flush itself, **from the schema**:

1. It builds a dependency graph of the tables from their foreign keys.
2. It writes **inserts**, then **updates**, then **deletes**.
3. Within a phase, referenced tables come first (and for deletes, last), one flush per
   group of tables.

So you do not order anything yourself. With a plain foreign key between two aggregates
(this example has no `relationship()` at all):

```python title="shop/infrastructure/library.py"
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

from shop.infrastructure.orm import Base


@dataclass(kw_only=True)
class AuthorState(DataclassState[UUID]):
    name: str


@dataclass(frozen=True, kw_only=True)
class AuthorSnapshot(DataclassSnapshot[UUID]):
    name: str


class Author(Aggregate[UUID, AuthorSnapshot, AuthorState]):
    pass


@dataclass(kw_only=True)
class BookState(DataclassState[UUID]):
    author_id: UUID
    title: str


@dataclass(frozen=True, kw_only=True)
class BookSnapshot(DataclassSnapshot[UUID]):
    author_id: UUID
    title: str


class Book(Aggregate[UUID, BookSnapshot, BookState]):
    pass


class AuthorORM(UuidPrimaryKey, VersionedMixin, Base):
    __tablename__ = "authors"
    name: Mapped[str] = mapped_column(String(100))


class BookORM(UuidPrimaryKey, VersionedMixin, Base):
    __tablename__ = "books"
    author_id: Mapped[UUID] = mapped_column(ForeignKey("authors.id"))  # a plain FK
    title: Mapped[str] = mapped_column(String(200))


class AuthorRepository(AlchemyRepository[Author, AuthorORM]):
    pass


class BookRepository(AlchemyRepository[Book, BookORM]):
    pass


class LibraryUow(AlchemyUnitOfWork):
    @cached_property
    def authors(self) -> AuthorRepository:
        return AuthorRepository(self)

    @cached_property
    def books(self) -> BookRepository:
        return BookRepository(self)
```

```python title="tests/test_library.py"
from uuid import uuid4

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from {{ import_name }}.infrastructure.persistence.sqlalchemy.alchemy_uow import AlchemyUowFactory

from shop.infrastructure.library import (
    Author,
    AuthorSnapshot,
    Book,
    BookSnapshot,
    LibraryUow,
)


async def test_a_child_added_before_its_parent_is_still_written_after_it(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    uows = AlchemyUowFactory(LibraryUow, session_factory)
    author = Author(AuthorSnapshot(id=uuid4(), name="Ursula"))
    book = Book(BookSnapshot(id=uuid4(), author_id=author.id, title="Earthsea"))

    async with uows() as uow:
        uow.books.add(book)  # registered FIRST ...
        uow.authors.add(author)  # ... but its parent is written first

    async with uows() as uow:
        assert await uow.books.get_by_id(book.id) is not None
```

Why inserts, then updates, then deletes? It keeps foreign keys valid in the common
cases: a child can be re-pointed to a **new** parent (insert, then update) before the
**old** parent is deleted. The same order is used by SQLAlchemy and Hibernate.

## When the schema cannot say it: `flush_order`

If one table must be written before another and **no foreign key says so**
(a dependency enforced by a trigger, say), list the ORM classes in the order you want,
parents first, in the `flush_order` attribute of your unit of work:

<!-- docs-test: skip -->
```python
class AlchemyShopUow(ShopUow, AlchemyUnitOfWork):
    flush_order = (CustomerORM, OrderORM)
```

Listed classes are written first, in that order (deletes in reverse), and everything
else follows in dependency order. It is your responsibility to list every class the
dependency involves.

## Cycles

Tables that reference each other in a cycle are written **together, in one flush**,
without any ordering among them. That works if the database can accept it, which means
declaring the constraints `DEFERRABLE INITIALLY DEFERRED`, so they are checked at the
end of the transaction:

<!-- docs-test: skip -->
```python
alpha_id: Mapped[UUID | None] = mapped_column(
    ForeignKey("alphas.id", deferrable=True, initially="DEFERRED")
)
```

!!! note "A `relationship()` does not help an id-based mapper"
    SQLAlchemy can break a cycle with `relationship(post_update=True)`, but only if
    your mapper assigns the **relationship attribute**. Copying an id into the
    foreign-key column, which is what id-based mappers do, is invisible to it. Use
    deferred constraints.

A cycle with **immediate** constraints cannot be written at all; the database rejects
it with a foreign-key error.

## Limits

These are deliberate, and tested:

- **Replacing a unique value is not supported.** Deleting a row and inserting a new
  one with the same unique value in one transaction fails with `DuplicateError`,
  because inserts run before deletes. Doing it the other way round would break the
  re-pointing case above, and the two conflict. Keep a transaction to one or the
  other, or change the value in an update.
- **Rows of the same table are not ordered by dependency.** A table that references
  itself (a tree stored as aggregates) gets its inserts in one statement, which the
  database checks at the end of the statement. Its **deletes** go out one by one in
  primary-key order, so deleting a parent and its child together can violate the
  foreign key when the parent's key sorts first. Use `ON DELETE CASCADE`.
- The order follows **foreign keys**. A dependency without a foreign key needs
  `flush_order`.

## See also

- [Transactions and consistency](../concepts/transactions-and-consistency.md) for the
  whole commit sequence.
