"""Runtime configuration for the wykoj frontend.

Environment variables take precedence; ``config.json`` (repository root or
working directory) is still supported for local development and the Docker
setup.  Serverless hosts such as Vercel have no writable disk, so everything
needed there must be provided through environment variables.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

# Environment variable -> config key (names are identical).
_ENV_KEYS = (
    "SECRET_KEY",
    "DB_URI",
    "JUDGE_HOST",
    "TEST_CASES_GITHUB",
    "TEST_CASES_REF",
    "TEST_CASES_DIR",
    "GITHUB_TOKEN",
    "FRONTEND_URL",
    "DEBUG_FLAG",
    "SLOW_REQUEST_THRESHOLD_MS",
    "TEST_CASES_REFRESH_SECONDS",
)


def on_vercel() -> bool:
    """True inside a Vercel Function (and with ``vercel dev``)."""
    return bool(os.environ.get("VERCEL") or os.environ.get("VERCEL_ENV"))


def _read_config_json() -> dict:
    candidates = []
    explicit = os.environ.get("WYKOJ_CONFIG")
    if explicit:
        candidates.append(Path(explicit))
    candidates.append(Path.cwd() / "config.json")
    candidates.append(REPO_ROOT / "config.json")
    for path in candidates:
        try:
            if path.is_file():
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    return data
        except (OSError, ValueError):
            continue
    return {}


def _as_bool(value, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def _as_int(value, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def load_config() -> dict:
    config = _read_config_json()
    for key in _ENV_KEYS:
        value = os.environ.get(key)
        if value is not None and value != "":
            config[key] = value

    config["DEBUG_FLAG"] = _as_bool(config.get("DEBUG_FLAG"), False)
    config["SLOW_REQUEST_THRESHOLD_MS"] = _as_int(
        config.get("SLOW_REQUEST_THRESHOLD_MS", 1000), 1000
    )
    config["TEST_CASES_REFRESH_SECONDS"] = _as_int(
        config.get("TEST_CASES_REFRESH_SECONDS", 300), 300
    )
    config["JUDGE_HOST"] = str(config.get("JUDGE_HOST") or "").rstrip("/")

    if not config.get("SECRET_KEY"):
        raise RuntimeError(
            "SECRET_KEY is not configured; set the SECRET_KEY environment variable "
            "or SECRET_KEY in config.json"
        )
    if not config.get("DB_URI"):
        raise RuntimeError(
            "DB_URI is not configured; set the DB_URI environment variable "
            "(e.g. mysql://user:password@host:3306/wykojdb)"
        )
    return config
