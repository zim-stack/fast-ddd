from http import HTTPStatus
from types import get_original_bases
from typing import get_args

import pytest

from fast_ddd.application.ports.repository import Repository, UnsupportedCapabilityError


class MinimalRepository(Repository[str, int]):
    async def get_by_id(self, id_: int) -> str | None:
        return None

    def add(self, agg: str) -> None: ...

    def remove(self, agg: str) -> None: ...


def test_the_three_core_operations_are_required() -> None:
    class Incomplete(Repository[str, int]):
        pass

    with pytest.raises(TypeError, match="abstract"):
        Incomplete()  # pyrefly: ignore[bad-instantiation]


def test_optional_capabilities_default_to_unsupported() -> None:
    assert MinimalRepository() is not None


async def test_row_locks_are_unsupported_by_default() -> None:
    with pytest.raises(UnsupportedCapabilityError, match="get_by_id_for_update"):
        await MinimalRepository().get_by_id_for_update(1)


async def test_next_id_is_unsupported_by_default() -> None:
    with pytest.raises(UnsupportedCapabilityError, match="next_id"):
        await MinimalRepository().next_id()


def test_the_error_maps_to_http_501() -> None:
    assert UnsupportedCapabilityError.status_code is HTTPStatus.NOT_IMPLEMENTED
    assert UnsupportedCapabilityError.error_code == "UNSUPPORTED_CAPABILITY"


def test_the_id_type_defaults_to_uuid() -> None:
    from uuid import UUID

    class Default(Repository[str]):
        async def get_by_id(self, id_: UUID) -> str | None:
            return None

        def add(self, agg: str) -> None: ...

        def remove(self, agg: str) -> None: ...

    (base,) = get_original_bases(Default)
    assert get_args(base) == (str, UUID)
