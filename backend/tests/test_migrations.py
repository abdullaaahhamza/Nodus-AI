"""Migrations build the same schema as the models (no pending autogenerate diff) and downgrade cleanly."""

from __future__ import annotations

from pathlib import Path

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import create_engine, inspect

import app.db.models  # noqa: F401
from app.db.base import Base

ROOT = Path(__file__).resolve().parents[1]


def test_upgrade_matches_models_and_downgrades(tmp_path, monkeypatch):
    url = f"sqlite:///{(tmp_path / 'm.db').as_posix()}"
    monkeypatch.setenv("DATABASE_URL", url)
    from app.core.config import get_settings

    get_settings.cache_clear()
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    try:
        command.upgrade(cfg, "head")
        engine = create_engine(url)
        with engine.connect() as conn:
            diff = compare_metadata(MigrationContext.configure(conn, opts={"compare_type": True}), Base.metadata)
        assert diff == [], diff
        assert len(inspect(engine).get_table_names()) == len(Base.metadata.tables) + 1  # + alembic_version
        command.downgrade(cfg, "base")
        assert inspect(create_engine(url)).get_table_names() == ["alembic_version"]
    finally:
        get_settings.cache_clear()
