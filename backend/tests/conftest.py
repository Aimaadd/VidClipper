"""Shared test fixtures: in-memory SQLite DB, FastAPI client, fake AWS clients.

Test files should add feature-specific fixtures locally rather than editing
this file, so parallel workstreams don't conflict.
"""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db import get_db
from app.main import app
from app.models import Base


@pytest.fixture()
def engine():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    yield engine
    engine.dispose()


@pytest.fixture()
def session_factory(engine):
    return sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


@pytest.fixture()
def db_session(session_factory):
    session = session_factory()
    yield session
    session.close()


@pytest.fixture()
def client(session_factory):
    def override_get_db():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


class FakeSQS:
    """Minimal SQS stand-in recording sent messages."""

    def __init__(self):
        self.sent: list[dict] = []

    def send_message(self, QueueUrl, MessageBody):
        self.sent.append({"QueueUrl": QueueUrl, "MessageBody": MessageBody})
        return {"MessageId": f"fake-{len(self.sent)}"}


class FakeS3:
    """Minimal S3 stand-in recording uploads."""

    def __init__(self):
        self.uploads: list[tuple] = []

    def upload_file(self, Filename, Bucket, Key, ExtraArgs=None):
        self.uploads.append((Filename, Bucket, Key, ExtraArgs))

    def generate_presigned_url(self, op, Params=None, ExpiresIn=3600):
        return f"https://fake-s3.local/{Params['Bucket']}/{Params['Key']}"


@pytest.fixture()
def fake_sqs(monkeypatch):
    fake = FakeSQS()
    monkeypatch.setattr("app.aws.sqs_client", lambda: fake)
    return fake


@pytest.fixture()
def fake_s3(monkeypatch):
    fake = FakeS3()
    monkeypatch.setattr("app.aws.s3_client", lambda: fake)
    return fake
