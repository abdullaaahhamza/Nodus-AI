"""The demo build-locally-then-copy path: every row arrives, and shared plans are re-pointed, not duplicated."""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db import models
from app.db.session import build_engine
from app.demo.seed import seed_demo
from app.demo.transfer import copy_all
from app.modules.identity.service import ensure_permissions, ensure_plans
from app.modules.organization.models import OrganizationSubscription, SubscriptionPlan


def test_copy_all_moves_every_row_and_reuses_target_plans():
    src = build_engine("sqlite://")
    models.Base.metadata.create_all(src)
    with Session(src) as db:
        seed_demo(db, days=130, n_medicines=4, branches=1)
        db.commit()

    dst = build_engine("sqlite://")
    models.Base.metadata.create_all(dst)
    with Session(dst) as db:  # target that already has its own plans and permissions
        ensure_permissions(db)
        ensure_plans(db)
        db.commit()
        target_plans = dict(db.execute(select(SubscriptionPlan.code, SubscriptionPlan.id)).all())

    written = copy_all(src, dst, chunk=50)

    with src.connect() as s, dst.connect() as d:
        for table in models.Base.metadata.sorted_tables:
            n_src = s.execute(select(func.count()).select_from(table)).scalar_one()
            n_dst = d.execute(select(func.count()).select_from(table)).scalar_one()
            assert n_dst == n_src, table.name
        assert "subscription_plans" not in written
        assert written["sales"] > 100
    with Session(dst) as db:
        sub = db.execute(select(OrganizationSubscription)).scalar_one()
        assert sub.plan_id in target_plans.values()
