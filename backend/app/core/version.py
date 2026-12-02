"""Code version stamped onto every stored result."""

from __future__ import annotations

from app.core.config import get_settings

APP_VERSION = "0.1.0"


def git_commit() -> str:
    return get_settings().git_commit
