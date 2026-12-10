from sqlalchemy import Integer, String, Table, Uuid, inspect
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from fast_ddd.infrastructure.persistence.sqlalchemy.orm import (
    NAMING_CONVENTION,
    IntPrimaryKey,
    StrPrimaryKey,
    VersionedMixin,
)

from .models import Base, CandidateORM, OrderORM, TokenORM, UserORM


class TestPrimaryKeys:
    def test_uuid_key_is_a_client_generated_uuid_column(self) -> None:
        column = TokenORM.__table__.c.id

        assert column.primary_key and isinstance(column.type, Uuid)

    def test_int_key_is_not_autoincrement(self) -> None:
        column = OrderORM.__table__.c.id

        assert column.primary_key and isinstance(column.type, Integer)
        assert column.autoincrement is False

    def test_str_key(self) -> None:
        class Other(DeclarativeBase):
            pass

        class Thing(StrPrimaryKey, Other):
            __tablename__ = "things"

        assert isinstance(Thing.__table__.c.id.type, String)
        assert Thing.__table__.c.id.primary_key


class TestVersionedMixin:
    def test_adds_a_version_column_with_a_default(self) -> None:
        column = OrderORM.__table__.c.version

        assert column.server_default is not None and column.default.arg == 1

    def test_the_version_column_is_the_optimistic_lock(self) -> None:
        assert inspect(OrderORM).version_id_col is OrderORM.__table__.c.version

    def test_table_inheritance_keeps_the_version_on_the_base_table_only(self) -> None:
        assert "version" in UserORM.__table__.c
        assert "version" not in CandidateORM.__table__.c
        assert inspect(CandidateORM).version_id_col is UserORM.__table__.c.version

    def test_extra_mapper_arguments_are_merged_with_the_version_setting(self) -> None:
        mapper = inspect(UserORM)

        assert mapper.polymorphic_on is not None  # from mapper_extra_args
        assert mapper.version_id_col is not None  # not lost

    def test_polymorphic_identities_are_registered(self) -> None:
        assert inspect(UserORM).polymorphic_map.keys() == {
            "user",
            "candidate",
            "recruiter",
        }

    def test_a_model_without_the_mixin_has_no_version_column(self) -> None:
        class Other(DeclarativeBase):
            pass

        class Plain(IntPrimaryKey, Other):
            __tablename__ = "plain"

        assert inspect(Plain).version_id_col is None

    def test_a_mapped_class_can_declare_its_own_columns_next_to_the_mixin(self) -> None:
        class Other(DeclarativeBase):
            pass

        class Thing(IntPrimaryKey, VersionedMixin, Other):
            __tablename__ = "things2"
            name: Mapped[str] = mapped_column(String(10))

        assert {"id", "version", "name"} <= set(Thing.__table__.c.keys())


class TestNamingConvention:
    def test_the_metadata_uses_the_convention(self) -> None:
        table = TokenORM.__table__
        assert isinstance(table, Table)

        constraint_names = {c.name for c in table.constraints}

        assert "pk_tokens" in constraint_names
        assert "uq_tokens_token" in constraint_names

    def test_convention_keys(self) -> None:
        assert set(NAMING_CONVENTION) == {"uq", "ix", "ck", "fk", "pk"}
        assert Base.metadata.naming_convention == NAMING_CONVENTION


def test_uuid_primary_key_has_no_database_default() -> None:
    # Ids come from the domain, never from the database.
    assert TokenORM.__table__.c.id.default is None
    assert TokenORM.__table__.c.id.server_default is None
