"""Engine and session factory. One session per request; the request dependency commits or rolls back."""

from __future__ import annotations

from collections.abc import Iterator

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool, StaticPool

from app.core.config import get_settings

_engine: Engine | None = None
_SessionLocal: sessionmaker[Session] | None = None


def build_engine(url: str) -> Engine:
    if url.startswith("sqlite"):
        engine = create_engine(url, connect_args={"check_same_thread": False}, poolclass=StaticPool, future=True)

        @event.listens_for(engine, "connect")
        def _fk_on(dbapi_conn, _):  # noqa: ANN001
            dbapi_conn.execute("PRAGMA foreign_keys=ON")
            # Let SQLAlchemy control transactions so SAVEPOINTs behave as on PostgreSQL.
            dbapi_conn.isolation_level = None

        @event.listens_for(engine, "begin")
        def _begin(conn):  # noqa: ANN001
            conn.exec_driver_sql("BEGIN")

        return engine
    settings = get_settings()
    if settings.serverless:
        # Each serverless instance is short-lived; rely on the provider's pooler (e.g. Neon's pooled URL).
        return create_engine(url, poolclass=NullPool, pool_pre_ping=True, future=True)
    return create_engine(
        url,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_pre_ping=True,
        future=True,
    )


def get_engine() -> Engine:
    global _engine, _SessionLocal
    if _engine is None:
        _engine = build_engine(get_settings().database_url)
        _SessionLocal = sessionmaker(bind=_engine, expire_on_commit=False, autoflush=False)
    return _engine


def set_engine(engine: Engine) -> None:
    """Used by tests to inject an engine."""
    global _engine, _SessionLocal
    _engine = engine
    _SessionLocal = sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)


def session_factory() -> sessionmaker[Session]:
    get_engine()
    assert _SessionLocal is not None
    return _SessionLocal


def get_db() -> Iterator[Session]:
    """Request-scoped session. Mutating endpoints commit explicitly *before* returning, so a failed commit
    becomes an error response instead of a success that silently did not persist. Anything uncommitted
    is rolled back on close."""
    db = session_factory()()
    try:
        yield db
    finally:
        db.rollback()
        if db.get_bind().dialect.name == "postgresql":
            db.execute(text("RESET app.current_org"))
            db.commit()
        db.close()
