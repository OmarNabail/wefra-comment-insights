import os

import pytest
from dotenv import load_dotenv
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError

from pipeline.config import PROJECT_ROOT
from pipeline.db import init_db, metadata


@pytest.fixture(scope="session")
def test_db_url():
    """TEST_DATABASE_URL from .env. Database tests fail (never skip) without it,
    so a test run can't look green while the database tests did not run."""
    load_dotenv(PROJECT_ROOT / ".env")
    url = os.environ.get("TEST_DATABASE_URL", "").strip()
    if not url:
        pytest.fail("TEST_DATABASE_URL is not set: copy .env.example to .env.", pytrace=False)
    return url


@pytest.fixture(scope="session")
def _test_database(test_db_url):
    """Create the test database once if it does not exist yet."""
    url = make_url(test_db_url)
    admin = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    try:
        conn = admin.connect()
    except OperationalError:
        conn = None  # fail outside the except block, so the long driver error is not shown
    if conn is None:
        pytest.fail(
            f"Postgres is not reachable at {url.host}:{url.port}. "
            "Start it with: powershell -ExecutionPolicy Bypass -File scripts/start-docker.ps1",
            pytrace=False,
        )
    with conn:
        exists = conn.execute(
            text("SELECT 1 FROM pg_database WHERE datname = :n"), {"n": url.database}
        ).scalar()
        if not exists:
            conn.execute(text(f'CREATE DATABASE "{url.database}"'))
    admin.dispose()
    return test_db_url


@pytest.fixture(scope="session")
def _schema_engine(_test_database):
    """Rebuild the schema once per test run (CREATE TABLE is slow on Docker/WSL)."""
    eng = create_engine(_test_database)
    metadata.drop_all(eng)
    init_db(eng)
    yield eng
    eng.dispose()


@pytest.fixture
def engine(_schema_engine):
    """Empty tables for every test. DELETE, not TRUNCATE: TRUNCATE rewrites table
    files on disk, which takes seconds on Docker/WSL, while test tables are tiny."""
    with _schema_engine.begin() as conn:
        for table in reversed(metadata.sorted_tables):  # children before parents
            conn.execute(table.delete())
    return _schema_engine
