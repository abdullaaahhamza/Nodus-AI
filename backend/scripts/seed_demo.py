"""Create the clearly-labelled synthetic demo tenant (is_demo=True). Refuses to run in production.

uv run python scripts/seed_demo.py --days 540 --password 'Your-Demo-Pass1!'
"""

from __future__ import annotations

import argparse
import secrets
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parents[2])]

from sqlalchemy import select  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app.core.config import get_settings  # noqa: E402
from app.db import models  # noqa: E402
from app.db.session import build_engine, get_engine, session_factory  # noqa: E402
from app.demo.seed import seed_demo  # noqa: E402
from app.demo.transfer import copy_all  # noqa: E402
from app.modules.identity.models import User  # noqa: E402


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--days", type=int, default=540)
    p.add_argument("--medicines", type=int, default=None, help="limit the catalogue size")
    p.add_argument("--branches", type=int, default=2)
    p.add_argument("--email", default="owner@nodus-demo.example.com")
    p.add_argument("--password", default=None, help="owner password (default: a random one, printed once)")
    p.add_argument(
        "--build-locally",
        action="store_true",
        help="build the data in memory, then copy it to DATABASE_URL in a few large batches (use for remote databases)",
    )
    args = p.parse_args()
    if get_settings().environment == "production":
        sys.exit("Refusing to create a demo tenant in production.")
    # The code is public, so never fall back to a password written in it: generate one unless given.
    password = args.password or secrets.token_urlsafe(12)
    kwargs = {"password": password}
    if args.build_locally:
        org = _build_and_copy(args, kwargs)
    else:
        with session_factory()() as db:
            org = seed_demo(
                db, days=args.days, n_medicines=args.medicines, branches=args.branches, email=args.email, **kwargs
            )
            db.commit()
    print(f"Demo organisation '{org.name}' ({org.id}) created. All data is synthetic.")
    print(f"Sign in as {args.email}" + ("" if args.password else f" with password: {password}  (shown once)"))


def _build_and_copy(args: argparse.Namespace, kwargs: dict):  # noqa: ANN202
    target = get_engine()
    with target.connect() as conn:
        if conn.execute(select(User.id).where(User.email == args.email)).first():
            sys.exit(f"{args.email} already exists on the target database; demo tenant already seeded.")
    local = build_engine("sqlite://")
    models.Base.metadata.create_all(local)
    print("Building demo data locally...", flush=True)
    with Session(local) as db:
        org = seed_demo(
            db, days=args.days, n_medicines=args.medicines, branches=args.branches, email=args.email, **kwargs
        )
        db.commit()
        org = SimpleNamespace(name=org.name, id=org.id)  # plain values: the local database is discarded below
    print("Copying to the target database in batches...", flush=True)
    written = copy_all(local, target)
    print(f"Copied {sum(written.values())} rows across {len(written)} tables.")
    return org


if __name__ == "__main__":
    main()
