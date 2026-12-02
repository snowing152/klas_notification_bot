import os
import time

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import sessionmaker

from app.database import database as db
from app.database.models import Base


@pytest_asyncio.fixture(scope="function", autouse=True)
async def isolated_database(tmp_path, monkeypatch):
    """Point every test at a throwaway SQLite file, never the production one.

    autouse matters here: the functions under test (save_user, get_user, ...)
    resolve the module-level AsyncSessionLocal at call time, so a test that
    forgot to request this fixture would happily write to bot_users.db.
    """
    # make_engine, so the suite runs with hide_parameters and secure_delete on
    engine = db.make_engine(f"sqlite+aiosqlite:///{tmp_path / 'test.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    session_factory = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(db, "engine", engine)
    monkeypatch.setattr(db, "AsyncSessionLocal", session_factory)

    yield engine

    await engine.dispose()


@pytest.fixture
def host_timezone():
    """Move the *process* clock to another zone, the way a US host would.

    app/config.py forces TZ=Asia/Seoul at import, so the test has to undo that
    to reproduce what the deployment actually looks like.

    Skipped where time.tzset does not exist (Windows): the process clock cannot
    be moved there, so these tests only run on Unix, like the deployment.
    """
    if not hasattr(time, "tzset"):
        pytest.skip("time.tzset is Unix-only; the host timezone cannot be changed here")

    original = os.environ.get("TZ")

    def _set(name: str):
        os.environ["TZ"] = name
        time.tzset()

    yield _set

    if original is None:
        del os.environ["TZ"]
    else:
        os.environ["TZ"] = original
    time.tzset()


@pytest_asyncio.fixture(scope="function")
async def test_engine(isolated_database):
    """Explicit alias for tests that want to name the dependency."""
    return isolated_database


@pytest_asyncio.fixture(scope="function")
async def test_session(isolated_database):
    """Session bound to the throwaway test database."""
    async_session = sessionmaker(
        isolated_database, class_=AsyncSession, expire_on_commit=False
    )
    async with async_session() as session:
        yield session


@pytest.fixture(autouse=True)
def fresh_login_limiter():
    """The failed-login counter is module-level; a test must not inherit it."""
    from app.services import login_limiter

    login_limiter._failures.clear()
    yield
    login_limiter._failures.clear()


@pytest.fixture(autouse=True)
def fresh_announcement_memory():
    """announcements remembers its sends per process; a test must not inherit them."""
    from app.services import announcements

    announcements._sent_this_process.clear()
    yield
    announcements._sent_this_process.clear()
