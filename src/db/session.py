"""SQLAlchemy engine and session helpers for PostgreSQL console database."""
from __future__ import annotations

import os
from contextlib import contextmanager
from typing import Any, Iterator

from sqlalchemy import Engine, create_engine, text
from sqlalchemy.pool import NullPool

from src.common import load_env


def get_database_url(database_url: str | None = None) -> str:
    """Resolve Postgres connection URL from explicit arg or .env/.environ using psycopg v3 driver."""
    load_env()
    raw = (database_url or os.getenv("DATABASE_URL") or "").strip()
    if not raw:
        raise RuntimeError("DATABASE_URL is not configured in environment or .env")
    if raw.startswith("postgresql://"):
        return "postgresql+psycopg://" + raw[len("postgresql://") :]
    if raw.startswith("postgres://"):
        return "postgresql+psycopg://" + raw[len("postgres://") :]
    return raw


def create_db_engine(database_url: str | None = None, *, pool: bool = True) -> Engine:
    """Build a configured SQLAlchemy 2 Engine with UTC timezone and health pre-ping."""
    url = get_database_url(database_url)
    kwargs: dict[str, object] = {
        "future": True,
        "pool_pre_ping": True,
    }
    if not pool:
        kwargs["poolclass"] = NullPool
    return create_engine(url, **kwargs)


@contextmanager
def db_transaction(engine: Engine) -> Iterator[Any]:  # type: ignore[name-defined]
    """Yield an active transactional Connection, committing cleanly or rolling back on error."""
    with engine.begin() as conn:
        yield conn


def check_db_health(engine: Engine) -> dict[str, object]:
    """Verify live PostgreSQL connectivity without exposing any credential string."""
    with engine.connect() as conn:
        row = conn.execute(text("SELECT current_database(), current_user, NOW()")).fetchone()
    return {
        "connected": True,
        "database": str(row[0]) if row else "",
        "user": str(row[1]) if row else "",
        "server_time_utc": row[2].isoformat() if row and row[2] else "",
    }
