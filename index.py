"""Vercel entrypoint for the Nodus API (Python runtime, FastAPI preset).

The backend package lives in backend/ and imports the shared top-level packages (ai_engine, genai, agents), so both
directories go on sys.path before the app is imported. Docker and local development do not use this file.
"""

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent
for _path in (_ROOT / "backend", _ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from app.main import app  # noqa: E402

__all__ = ["app"]
