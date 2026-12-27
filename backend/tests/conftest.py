"""Shared pytest fixtures using isolated temp SQLite (or TEST_DATABASE_URL)."""

from __future__ import annotations

import os
from collections.abc import Generator
from pathlib import Path

os.environ.setdefault("JWT_SECRET", "test-secret-key-for-pytest-suite-only")

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from app.api.deps import get_db
from app.db.base import Base
from app.db.session import build_engine
from app.main import app


@pytest.fixture()
def db_session(tmp_path: Path) -> Generator[Session, None, None]:
    test_db_url = os.getenv("TEST_DATABASE_URL")
    if test_db_url:
        engine = build_engine(test_db_url)
    else:
        db_file = tmp_path / "test.sqlite3"
        engine = build_engine(f"sqlite:///{db_file}")

    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    testing_session = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)

    session = testing_session()
    try:
        yield session
    finally:
        session.close()
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


@pytest.fixture()
def client(db_session: Session) -> Generator[TestClient, None, None]:
    from app.core.rate_limit import reset_rate_limits

    reset_rate_limits()

    def _override_get_db() -> Generator[Session, None, None]:
        yield db_session

    app.dependency_overrides[get_db] = _override_get_db
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()
    reset_rate_limits()
