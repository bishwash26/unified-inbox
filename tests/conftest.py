import os

import pytest


@pytest.fixture()
def client(tmp_path, monkeypatch):
    pg = os.getenv("TEST_DATABASE_URL")  # e.g. postgresql://app@localhost:5433/inbox_test to test on Postgres
    monkeypatch.setenv("DATABASE_URL", pg or f"sqlite:///{tmp_path.as_posix()}/test.db")
    monkeypatch.setenv("AUTH_MODE", "dev")
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    from app.config import reset_settings
    from app.db import reset_engine
    reset_settings()
    reset_engine()
    if pg:
        from app.db import Base, get_engine
        from app import models  # noqa: F401
        Base.metadata.drop_all(get_engine())
    from fastapi.testclient import TestClient
    from app.main import app
    with TestClient(app) as c:
        yield c
    reset_engine()
    reset_settings()


def login(client, email="owner@example.com"):
    r = client.post("/auth/dev-login", data={"email": email}, follow_redirects=False)
    assert r.status_code == 303, r.text
    return r


def csrf(client):
    from app.auth import read_session_cookie
    return read_session_cookie(client.cookies.get("inbox_session")).csrf


def ingest_key(client):
    from app.db import SessionLocal
    from app.models import Org
    db = SessionLocal()
    try:
        return db.query(Org).first().ingest_key
    finally:
        db.close()
