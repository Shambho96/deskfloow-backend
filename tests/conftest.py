"""Test bootstrap.

Default: in-memory SQLite (fast business-logic tests).
PostgreSQL: set TEST_DATABASE_URL=postgresql+asyncpg://user:pass@localhost:5432/deskfloow_test
            to run the SAME suite plus PostgreSQL-only tests (exclusion constraint, locking, concurrency).
Safety: refuses to run against the configured application database or any *.neon.tech host.
"""

import os

from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles

_PG_URL = os.getenv("TEST_DATABASE_URL", "").strip()

if _PG_URL:
    _app_url = ""
    try:
        from dotenv import dotenv_values  # optional

        _app_url = (dotenv_values(".env").get("DATABASE_URL") or "").strip()
    except Exception:
        try:
            for line in open(".env", encoding="utf-8"):
                if line.strip().startswith("DATABASE_URL="):
                    _app_url = line.split("=", 1)[1].strip()
        except FileNotFoundError:
            pass
    if "neon.tech" in _PG_URL or (_app_url and _PG_URL == _app_url):
        raise RuntimeError("TEST_DATABASE_URL must point to a disposable local test database, not the app database.")
    if "test" not in _PG_URL.rsplit("/", 1)[-1].lower():
        raise RuntimeError("TEST_DATABASE_URL database name must contain 'test' (safety guard against data loss).")
    os.environ["DATABASE_URL"] = _PG_URL
    os.environ.pop("TESTING", None)
    import app.db.session  # noqa: F401  (bind engine to PostgreSQL before test modules set TESTING)
else:
    os.environ["TESTING"] = "True"


@compiles(JSONB, "sqlite")
def _jsonb_on_sqlite(type_, compiler, **kw):  # pragma: no cover - test infrastructure only
    return "JSON"


def is_postgres() -> bool:
    return bool(_PG_URL)


import pytest_asyncio  # noqa: E402


@pytest_asyncio.fixture(scope="session", autouse=True)
async def _dispose_engine_after_session():
    """Ensure aiosqlite background threads / asyncpg pools close cleanly before loop shutdown."""
    yield
    from app.db.session import engine

    await engine.dispose()
