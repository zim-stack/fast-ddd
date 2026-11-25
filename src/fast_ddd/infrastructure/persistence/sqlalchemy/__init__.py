"""SQLAlchemy (async) integration for the persistence layer.

Requires the optional dependency: `pip install "fast-ddd[sqlalchemy]"`.
"""

try:
    import sqlalchemy  # noqa: F401
except ImportError as exc:  # pragma: no cover - exercised only without the extra
    raise ImportError(
        "fast_ddd.infrastructure.persistence.sqlalchemy needs the optional "
        'dependency SQLAlchemy: pip install "fast-ddd[sqlalchemy]"'
    ) from exc
