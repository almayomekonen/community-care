"""Tiny .env loader and typed environment readers (no third-party dependency)."""

from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import unquote, urlparse


def load_dotenv(path: Path) -> None:
    """Load KEY=VALUE lines from ``path`` without overriding real environment variables."""
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key.strip(), value)


def env_str(key: str, default: str = "") -> str:
    return os.environ.get(key, default).strip()


def env_bool(key: str, default: bool = False) -> bool:
    raw = os.environ.get(key)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def env_int(key: str, default: int) -> int:
    try:
        return int(os.environ.get(key, "") or default)
    except ValueError:
        return default


def env_list(key: str, default: str = "") -> list[str]:
    return [item.strip() for item in env_str(key, default).split(",") if item.strip()]


def database_config(url: str, base_dir: Path) -> dict:
    """Translate DATABASE_URL into a Django DATABASES entry (sqlite or postgres)."""
    if not url:
        return {"ENGINE": "django.db.backends.sqlite3", "NAME": base_dir / "db.sqlite3"}
    parsed = urlparse(url)
    if parsed.scheme == "sqlite":
        # sqlite:///file.sqlite3 -> next to the code; sqlite:////data/file.sqlite3 -> absolute path (a mounted volume)
        absolute = parsed.path.startswith("//")
        name = parsed.path.lstrip("/") or "db.sqlite3"
        return {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": Path("/" + name) if absolute else base_dir / name,
            # Several server processes share the file: wait for a lock instead of failing, and use write-ahead logging.
            "OPTIONS": {"timeout": 20, "transaction_mode": "IMMEDIATE", "init_command": "PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL;"},
        }
    if parsed.scheme in {"postgres", "postgresql"}:
        return {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": parsed.path.lstrip("/"),
            "USER": unquote(parsed.username or ""),
            "PASSWORD": unquote(parsed.password or ""),
            "HOST": parsed.hostname or "",
            "PORT": str(parsed.port or ""),
        }
    raise ValueError("Unsupported DATABASE_URL scheme (use sqlite:/// or postgres://)")
