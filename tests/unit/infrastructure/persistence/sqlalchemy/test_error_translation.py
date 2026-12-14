from sqlalchemy.exc import DBAPIError

from fast_ddd.application.ports.exceptions import ConcurrencyError, DuplicateError
from fast_ddd.infrastructure.persistence.sqlalchemy.dialects import (
    DialectCapabilities,
    ErrorKind,
    capabilities_for,
)
from fast_ddd.infrastructure.persistence.sqlalchemy.errors import (
    constraint_name,
    translate_database_error,
)


class DriverError(Exception):
    """A driver error carrying whichever attributes a test sets."""

    def __init__(self, message: str = "driver error", **attributes: object) -> None:
        super().__init__(message)
        for name, value in attributes.items():
            setattr(self, name, value)


def db_error(orig: BaseException) -> DBAPIError:
    return DBAPIError("INSERT ...", {}, orig)


PG = capabilities_for("postgresql")
SQLITE = capabilities_for("sqlite")


class TestPostgresql:
    def test_unique_violation_becomes_a_duplicate_with_the_constraint(self) -> None:
        error = db_error(
            DriverError(sqlstate="23505", constraint_name="uq_tokens_token")
        )

        result = translate_database_error(error, PG)

        assert (
            isinstance(result, DuplicateError)
            and result.constraint == "uq_tokens_token"
        )

    def test_serialization_failure_becomes_a_concurrency_error(self) -> None:
        result = translate_database_error(db_error(DriverError(sqlstate="40001")), PG)

        assert isinstance(result, ConcurrencyError) and result.retryable

    def test_a_deadlock_becomes_a_concurrency_error(self) -> None:
        result = translate_database_error(db_error(DriverError(sqlstate="40P01")), PG)

        assert isinstance(result, ConcurrencyError)

    def test_other_states_are_left_alone(self) -> None:
        for state in (
            "23503",
            "55P03",
            "42P01",
            "XX000",
        ):  # FK, lock not available, ...
            assert (
                translate_database_error(db_error(DriverError(sqlstate=state)), PG)
                is None
            )

    def test_the_state_is_found_through_wrapped_driver_errors(self) -> None:
        inner = DriverError(sqlstate="23505", constraint_name="uq")
        outer = Exception("adapter wrapper")
        outer.__cause__ = inner

        assert isinstance(translate_database_error(db_error(outer), PG), DuplicateError)

    def test_psycopg_style_diagnostics_provide_the_constraint(self) -> None:
        diag = DriverError(constraint_name="uq_users_email")
        error = db_error(DriverError(sqlstate="23505", diag=diag))

        result = translate_database_error(error, PG)

        assert (
            isinstance(result, DuplicateError) and result.constraint == "uq_users_email"
        )

    def test_a_missing_constraint_name_is_none(self) -> None:
        result = translate_database_error(db_error(DriverError(sqlstate="23505")), PG)

        assert isinstance(result, DuplicateError) and result.constraint is None


class TestSqlite:
    def test_unique_violation_becomes_a_duplicate_named_after_the_columns(self) -> None:
        error = db_error(
            DriverError(
                "UNIQUE constraint failed: tokens.token",
                sqlite_errorname="SQLITE_CONSTRAINT_UNIQUE",
            )
        )

        result = translate_database_error(error, SQLITE)

        assert (
            isinstance(result, DuplicateError) and result.constraint == "tokens.token"
        )

    def test_a_primary_key_violation_is_a_duplicate_too(self) -> None:
        error = db_error(
            DriverError(
                "UNIQUE constraint failed: t.id",
                sqlite_errorname="SQLITE_CONSTRAINT_PRIMARYKEY",
            )
        )

        assert isinstance(translate_database_error(error, SQLITE), DuplicateError)

    def test_a_busy_database_is_a_retryable_conflict(self) -> None:
        for name in ("SQLITE_BUSY", "SQLITE_LOCKED", "SQLITE_BUSY_SNAPSHOT"):
            result = translate_database_error(
                db_error(DriverError(sqlite_errorname=name)), SQLITE
            )
            assert isinstance(result, ConcurrencyError)

    def test_other_constraint_failures_are_left_alone(self) -> None:
        error = db_error(DriverError(sqlite_errorname="SQLITE_CONSTRAINT_FOREIGNKEY"))

        assert translate_database_error(error, SQLITE) is None

    def test_an_error_without_a_sqlite_name_is_left_alone(self) -> None:
        assert translate_database_error(db_error(DriverError()), SQLITE) is None

    def test_the_name_is_found_through_the_cause_chain(self) -> None:
        inner = DriverError(
            "UNIQUE constraint failed: a.b", sqlite_errorname="SQLITE_CONSTRAINT_UNIQUE"
        )
        outer = Exception("aiosqlite wrapper")
        outer.__cause__ = inner

        assert isinstance(
            translate_database_error(db_error(outer), SQLITE), DuplicateError
        )


class TestUnknownDatabases:
    def test_nothing_is_translated_without_a_classifier(self) -> None:
        error = db_error(DriverError(sqlstate="23505"))

        assert translate_database_error(error, DialectCapabilities()) is None

    def test_a_registered_classifier_is_used(self) -> None:
        caps = DialectCapabilities(classify_error=lambda _e: ErrorKind.CONFLICT)

        assert isinstance(
            translate_database_error(db_error(DriverError()), caps), ConcurrencyError
        )


class TestConstraintName:
    def test_none_when_the_database_does_not_say(self) -> None:
        assert constraint_name(db_error(DriverError("something else"))) is None

    def test_multi_column_sqlite_messages_are_kept_whole(self) -> None:
        error = db_error(DriverError("UNIQUE constraint failed: t.a, t.b"))

        assert constraint_name(error) == "t.a, t.b"
