"""Copy a freshly built demo database into a remote one in a few large batches.

Seeding row by row over the internet means thousands of round trips inside one long transaction, which hosted
databases may cut off. Instead the demo tenant is built in a local in-memory SQLite database and every table is
copied in multi-row INSERTs, parents before children, inside one short transaction on the target.

Shared reference tables (permissions, subscription plans) may already exist on the target, with other ids for the
plans: existing permissions are kept, and references to plans are pointed at the target's plan with the same code.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import Engine, Table, insert, select
from sqlalchemy.dialects import postgresql, sqlite

from app.db import models


def _insert(table: Table, dialect: str, skip_existing: bool) -> Any:
    if not skip_existing:
        return insert(table)
    module = postgresql if dialect == "postgresql" else sqlite
    return module.insert(table).on_conflict_do_nothing()


def copy_all(src: Engine, dst: Engine, chunk: int = 2000) -> dict[str, int]:
    """Copy every row of every model table from src to dst. Returns rows written per table."""
    written: dict[str, int] = {}
    plans = models.Base.metadata.tables["subscription_plans"]
    with src.connect() as s, dst.begin() as d:
        if d.dialect.name == "postgresql":
            # SQLite hands back naive UTC timestamps; make the target read them as UTC.
            d.exec_driver_sql("SET LOCAL TIME ZONE 'UTC'")
        existing_plans = dict(d.execute(select(plans.c.code, plans.c.id)).all())
        plan_ids: dict[Any, Any] = {}
        for table in models.Base.metadata.sorted_tables:
            rows = [dict(r) for r in s.execute(select(table)).mappings()]
            if table is plans:
                plan_ids = {r["id"]: existing_plans[r["code"]] for r in rows if r["code"] in existing_plans}
                rows = [r for r in rows if r["code"] not in existing_plans]
            plan_cols = [c.key for c in table.c if any(fk.column is plans.c.id for fk in c.foreign_keys)]
            for r in rows:
                for col in plan_cols:
                    r[col] = plan_ids.get(r[col], r[col])
            stmt = _insert(table, d.dialect.name, skip_existing=table.name == "permissions")
            for i in range(0, len(rows), chunk):
                d.execute(stmt, rows[i : i + chunk])
            if rows:
                written[table.name] = len(rows)
    return written
