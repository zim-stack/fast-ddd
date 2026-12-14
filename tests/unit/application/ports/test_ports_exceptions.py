from http import HTTPStatus

from fast_ddd.application.exceptions import ApplicationError
from fast_ddd.application.ports.exceptions import (
    ConcurrencyError,
    DuplicateError,
    TransientError,
    UnitOfWorkStateError,
)


def test_concurrency_errors_are_transient_and_retryable() -> None:
    error = ConcurrencyError()

    assert isinstance(error, TransientError) and isinstance(error, ApplicationError)
    assert error.retryable is True
    assert error.status_code is HTTPStatus.CONFLICT
    assert error.error_code == "CONCURRENCY_CONFLICT"


def test_a_transient_error_maps_to_service_unavailable_by_default() -> None:
    assert TransientError.status_code is HTTPStatus.SERVICE_UNAVAILABLE


def test_a_custom_message_replaces_the_default() -> None:
    assert ConcurrencyError("lost the race").message == "lost the race"
    assert "concurrently" in ConcurrencyError().message


def test_duplicate_errors_keep_the_constraint_name() -> None:
    error = DuplicateError(constraint="uq_users_email")

    assert error.constraint == "uq_users_email"
    assert error.status_code is HTTPStatus.CONFLICT


def test_duplicate_errors_are_not_transient() -> None:
    assert not isinstance(DuplicateError(), TransientError)


def test_duplicate_constraint_is_optional() -> None:
    assert DuplicateError().constraint is None
    assert DuplicateError("already there").message == "already there"


def test_state_errors_are_plain_runtime_errors() -> None:
    # A programming error: it is never translated, retried or mapped to HTTP.
    assert issubclass(UnitOfWorkStateError, RuntimeError)
    assert not issubclass(UnitOfWorkStateError, ApplicationError)
