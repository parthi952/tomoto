import os
from uuid import uuid4

os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://user:pass@localhost/test")
os.environ.setdefault("JWT_SECRET", "test-only-secret-key-with-at-least-32-characters")

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from connectionDB import get_db


class FakeSession:
    def __init__(self):
        self.scalar_result = None
        self.added = []
        self.entities = {}
        self.commit_count = 0
        self.last_statement = None
        self.refreshed_entity = None
        self.execution_result = []

    async def scalar(self, statement):
        self.last_statement = statement
        return self.scalar_result

    async def get(self, model, item_id):
        return self.entities.get((model, item_id))

    async def execute(self, statement):
        self.last_statement = statement
        return FakeResult(self.execution_result)

    def add(self, entity):
        if hasattr(entity, "public_id") and entity.public_id is None:
            entity.public_id = uuid4()
        self.added.append(entity)

    async def commit(self):
        self.commit_count += 1
        for entity in self.added:
            if getattr(entity, "id", None) is None:
                entity.id = len(self.added)
            if hasattr(entity, "is_active") and entity.is_active is None:
                entity.is_active = True

    async def flush(self):
        for entity in self.added:
            if getattr(entity, "id", None) is None:
                entity.id = len(self.added)

    async def refresh(self, entity):
        self.refreshed_entity = entity

    async def rollback(self):
        pass


class FakeResult:
    def __init__(self, rows):
        self.rows = rows

    def mappings(self):
        return self

    def scalars(self):
        return self

    def all(self):
        return self.rows


@pytest.fixture
def fake_session():
    return FakeSession()


@pytest.fixture
def client_factory():
    def create_client(router, db):
        app = FastAPI()
        app.include_router(router)

        async def override_get_db():
            yield db

        app.dependency_overrides[get_db] = override_get_db
        return TestClient(app)

    return create_client
