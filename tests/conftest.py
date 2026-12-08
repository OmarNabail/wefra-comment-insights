import os

import pytest
from dotenv import load_dotenv
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from pipeline.config import PROJECT_ROOT
from pipeline.db import init_db, metadata


@pytest.fixture(scope="session")
def test_db_url():
    """TEST_DATABASE_URL from .env; database tests are skipped if it is not set."""
    load_dotenv(PROJECT_ROOT / ".env")
    url = os.environ.get("TEST_DATABASE_URL", "").strip()
    if not url:
        pytest.skip("TEST_DATABASE_URL not set")
    return url


@pytest.fixture(scope="session")
def _test_database(test_db_url):
    """Create the test database once if it does not exist yet."""
    url = make_url(test_db_url)
    admin = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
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
