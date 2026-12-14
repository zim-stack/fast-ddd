from sqlalchemy import ClauseElement
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.exc import DBAPIError

from fast_ddd.infrastructure.persistence.sqlalchemy.dialects import (
    DialectCapabilities,
    capabilities_for,
    insert_values,
    is_lock_not_available,
    register_dialect,
    sqlstate_of,
)

from .models import TokenORM


class FakeDriverError(Exception):
    def __init__(self, sqlstate: str | None = None, pgcode: str | None = None) -> None:
        super().__init__("driver error")
        if sqlstate:
            self.sqlstate = sqlstate
        if pgcode:
            self.pgcode = pgcode


def db_error(orig: BaseException) -> DBAPIError:
    return DBAPIError("SELECT 1", {}, orig)


class TestCapabilities:
    def test_postgresql_supports_everything_optional(self) -> None:
        caps = capabilities_for("postgresql")

        assert caps.row_locks and caps.nowait and caps.sequences
        assert caps.insert_ignore is not None
        assert "55P03" in caps.lock_not_available_sqlstates

    def test_sqlite_has_no_row_locks_but_a_conflict_safe_insert(self) -> None:
        caps = capabilities_for("sqlite")

        assert not caps.row_locks and not caps.nowait and not caps.sequences
        assert caps.insert_ignore is not None

    def test_an_unknown_database_supports_nothing_optional(self) -> None:
        caps = capabilities_for("somedb")

        assert caps == DialectCapabilities()
        assert caps.insert_ignore is None

    def test_another_database_can_be_registered(self) -> None:
        register_dialect("mydb", DialectCapabilities(row_locks=True))
        try:
            assert capabilities_for("mydb").row_locks
        finally:
            from fast_ddd.infrastructure.persistence.sqlalchemy import dialects

            dialects._REGISTRY.pop("mydb")


class TestSqlstate:
    def test_a_code_on_the_driver_error_is_found(self) -> None:
        assert sqlstate_of(db_error(FakeDriverError(sqlstate="55P03"))) == "55P03"

    def test_pgcode_is_understood(self) -> None:
        assert sqlstate_of(db_error(FakeDriverError(pgcode="23505"))) == "23505"

    def test_wrapped_driver_errors_are_walked(self) -> None:
        outer = Exception("adapter")
        outer.__cause__ = FakeDriverError(sqlstate="40001")

        assert sqlstate_of(db_error(outer)) == "40001"

    def test_no_code_means_none(self) -> None:
        assert sqlstate_of(db_error(Exception("plain"))) is None

    def test_lock_not_available_is_recognised_per_database(self) -> None:
        pg = capabilities_for("postgresql")

        assert is_lock_not_available(db_error(FakeDriverError(sqlstate="55P03")), pg)
        assert not is_lock_not_available(
            db_error(FakeDriverError(sqlstate="23505")), pg
        )
        assert not is_lock_not_available(
            db_error(FakeDriverError(sqlstate="55P03")), capabilities_for("sqlite")
        )


class TestInsertValues:
    def test_only_explicitly_set_columns_are_returned(self) -> None:
        from datetime import datetime
        from uuid import uuid4

        orm = TokenORM(
            id=uuid4(), user_id=uuid4(), token="t", expires_at=datetime(2030, 1, 1)
        )

        values = insert_values(orm)

        assert set(values) == {"id", "user_id", "token", "expires_at"}
        assert (
            "version" not in values and "created_at" not in values
        )  # left to the database

    def test_the_polymorphic_discriminator_is_set_automatically(self) -> None:
        from uuid import uuid4

        from .models import UserORM

        values = insert_values(UserORM(id=uuid4(), name="x"))

        assert values["kind"] == "user"


def test_sqlite_insert_ignore_statement_compiles_with_returning() -> None:
    insert_ignore = capabilities_for("sqlite").insert_ignore
    assert insert_ignore is not None

    stmt = insert_ignore(TokenORM, [{"id": 1, "token": "a"}], [TokenORM.token])
    assert isinstance(stmt, ClauseElement)

    sql = str(stmt.compile(dialect=sqlite.dialect()))

    assert "ON CONFLICT" in sql and "DO NOTHING" in sql and "RETURNING" in sql


def test_postgresql_insert_ignore_statement_compiles_with_returning() -> None:
    insert_ignore = capabilities_for("postgresql").insert_ignore
    assert insert_ignore is not None

    stmt = insert_ignore(TokenORM, [{"id": 1, "token": "a"}], [TokenORM.token])
    assert isinstance(stmt, ClauseElement)

    sql = str(stmt.compile(dialect=postgresql.dialect()))

    assert "ON CONFLICT" in sql and "DO NOTHING" in sql and "RETURNING" in sql


class TestAdditionalCapabilities:
    def test_postgresql_can_skip_locked_rows_and_classifies_errors(self) -> None:
        caps = capabilities_for("postgresql")

        assert caps.skip_locked and caps.classify_error is not None
        assert not caps.serializes_writers

    def test_sqlite_serializes_writers_instead_of_locking_rows(self) -> None:
        caps = capabilities_for("sqlite")

        assert caps.serializes_writers and not caps.skip_locked
        assert caps.classify_error is not None

    def test_unknown_databases_have_none_of_them(self) -> None:
        caps = capabilities_for("somedb")

        assert (
            not caps.skip_locked
            and not caps.serializes_writers
            and caps.classify_error is None
        )
