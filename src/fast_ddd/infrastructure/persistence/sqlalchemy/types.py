"""Column types for domain values that are not plain database values."""

from typing import Any

from sqlalchemy.types import TypeDecorator, TypeEngine

from fast_ddd.domain.models import adapter_for


class _ValueObjectType(TypeDecorator[Any]):
    """Stores a single-field value object as its underlying value.

    Do not use directly: `value_object_type()` builds a subclass bound to one
    value object class.
    """

    cache_ok = True
    _vo_cls: type
    _attribute: str

    def process_bind_param(self, value: Any, dialect: Any) -> Any:
        if value is None:
            return None
        # Raw values are accepted too, so `column == uuid` works as well as `column == OrderId(uuid)`.
        return (
            getattr(value, self._attribute)
            if isinstance(value, self._vo_cls)
            else value
        )

    def process_result_value(self, value: Any, dialect: Any) -> Any:
        return None if value is None else self._vo_cls(**{self._attribute: value})

    @property
    def python_type(self) -> type:
        return self._vo_cls


def value_object_type(
    vo_cls: type, impl: TypeEngine[Any], *, attribute: str | None = None
) -> TypeDecorator[Any]:
    """Column type that maps a single-field value object to its field.

    Use it for ids and other simple value objects, so a mapper can copy the
    domain value straight into the column (and back) without converting:
        ```python
        @dataclass(frozen=True)
        class OrderId:
            value: UUID

        class OrderORM(VersionedMixin, Base):
            id: Mapped[OrderId] = mapped_column(
                value_object_type(OrderId, Uuid()), primary_key=True
            )
        ```
    Args:
        vo_cls: The value object class (a frozen dataclass or attrs class).
        impl: The database type of the underlying field (`Uuid()`, `Integer()`, ...).
        attribute: The field holding the value. Optional if the class has
            exactly one constructor field.

    Raises:
        TypeError: If the class is not a dataclass/attrs class, or `attribute`
            is needed but missing.
    """
    adapter = adapter_for(vo_cls)
    if adapter is None:
        raise TypeError(f"{vo_cls!r} must be a dataclass or an attrs class")
    if attribute is None:
        init_fields = [f for f in adapter.fields(vo_cls) if f.init]
        if len(init_fields) != 1:
            raise TypeError(
                f"{vo_cls.__qualname__} has {len(init_fields)} fields; "
                "pass attribute= to say which one is stored"
            )
        attribute = init_fields[0].init_name
    bound = type(
        f"{vo_cls.__name__}Type",
        (_ValueObjectType,),
        {"impl": impl, "_vo_cls": vo_cls, "_attribute": attribute, "cache_ok": True},
    )
    return bound()
