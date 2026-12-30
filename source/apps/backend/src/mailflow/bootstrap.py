"""Process bootstrap: locate and load the repository ``.env``.

Configuration is read from the *process environment*.  This module is the one
place that populates it from a file, so tests and CI can simply set real
environment variables and nothing surprising happens behind their back.

Existing environment variables always win over the file - a value exported in
the shell is never overwritten by ``.env``.
"""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

ENV_FILENAME = ".env"


def find_repo_root(start: Path | None = None) -> Path:
    """Walk upwards until the monorepo marker is found."""
    current = (start or Path(__file__).resolve()).parent
    for candidate in [current, *current.parents]:
        if (candidate / "docker-compose.yml").is_file() and (candidate / "apps").is_dir():
            return candidate
    # Fallback: <repo>/apps/backend/src/mailflow/bootstrap.py -> <repo>
    return Path(__file__).resolve().parents[4]


def load_env(*, override: bool = False) -> Path | None:
    """Load ``<repo>/.env`` if present.  Returns the path that was used."""
    if os.getenv("MAILFLOW_SKIP_DOTENV") == "1":
        return None
    env_path = find_repo_root() / ENV_FILENAME
    if env_path.is_file():
        load_dotenv(env_path, override=override)
        return env_path
    return None
