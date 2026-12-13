"""Create the clearly-labelled synthetic demo tenant (is_demo=True). Refuses to run in production.

uv run python scripts/seed_demo.py --days 540 --password 'Your-Demo-Pass1!'
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parents[2])]

from app.core.config import get_settings  # noqa: E402
from app.db.session import session_factory  # noqa: E402
from app.demo.seed import seed_demo  # noqa: E402


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--days", type=int, default=540)
    p.add_argument("--medicines", type=int, default=None, help="limit the catalogue size")
    p.add_argument("--branches", type=int, default=2)
    p.add_argument("--email", default="owner@nodus-demo.example.com")
    p.add_argument("--password", default=None, help="owner password (default: the documented demo password)")
    args = p.parse_args()
    if get_settings().environment == "production":
        sys.exit("Refusing to create a demo tenant in production.")
    kwargs = {"password": args.password} if args.password else {}
    with session_factory()() as db:
        org = seed_demo(
            db, days=args.days, n_medicines=args.medicines, branches=args.branches, email=args.email, **kwargs
        )
        db.commit()
        print(f"Demo organisation '{org.name}' ({org.id}) created. Sign in as {args.email}. All data is synthetic.")


if __name__ == "__main__":
    main()
