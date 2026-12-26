import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError

from App.api.orders import create_order
from App.api.schemas import ApiOrderCreate, OrderItemInput
from App.api.support import _run_support_tool, ask_support
from App.api.schemas import SupportAskInput
from connectionDB import settings
from service.order_state import normalize_order_status, validate_transition


class FakeResult:
    def __init__(self, rows):
        self.rows = rows

    def scalars(self):
        return self

    def all(self):
        return self.rows


class FakeOrderDatabase:
    def __init__(self):
        self.order = None
        self.menu_item = SimpleNamespace(
            id=8,
            price=Decimal("12.50"),
            is_available=True,
            restaurant_id=3,
        )
        self.commits = 0
        self.added = []

    async def scalar(self, _statement):
        return self.order

    async def execute(self, _statement):
        return FakeResult([self.menu_item])

    async def get(self, _model, _item_id):
        return SimpleNamespace(latitude=None, longitude=None)

    def add(self, entity):
        self.added.append(entity)
        if entity.__class__.__name__ == "Order":
            self.order = entity

    def add_all(self, entities):
        self.added.extend(entities)

    async def flush(self):
        self.order.id = 42
        self.order.public_id = uuid4()
        self.order.status = "PLACED"

    async def commit(self):
        self.commits += 1

    async def refresh(self, _entity):
        pass

    async def rollback(self):
        self.order = None


def test_order_state_machine_normalizes_legacy_values_and_rejects_skips():
    assert normalize_order_status("preparing") == "ACCEPTED"
    validate_transition("PLACED", "ACCEPTED", "restaurant")
    with pytest.raises(HTTPException) as error:
        validate_transition("PLACED", "DELIVERED", "rider")
    assert error.value.status_code == 409


@pytest.mark.asyncio
async def test_order_creation_reuses_idempotency_key_and_rejects_changed_body():
    db = FakeOrderDatabase()
    user = {"sub": "15", "role": "customer"}
    payload = ApiOrderCreate(
        restaurant_id=3,
        delivery_address="12 Test Street",
        items=[OrderItemInput(menu_item_id=8, quantity=2)],
    )

    first = await create_order(payload, "request-1", user, db)
    second = await create_order(payload, "request-1", user, db)

    assert first == second
    assert first.model_dump() == {"id": 42, "status": "PLACED", "total": "25.00"}
    assert db.commits == 1

    changed_payload = payload.model_copy(
        update={"items": [OrderItemInput(menu_item_id=8, quantity=1)]}
    )
    with pytest.raises(HTTPException) as error:
        await create_order(changed_payload, "request-1", user, db)
    assert error.value.status_code == 409


@pytest.mark.asyncio
async def test_concurrent_order_requests_with_same_key_create_one_order():
    class SharedStore:
        def __init__(self):
            self.order = None
            self.read_count = 0
            self.readers_ready = asyncio.Event()
            self.commit_lock = asyncio.Lock()
            self.commits = 0
            self.menu_item = SimpleNamespace(
                id=8,
                price=Decimal("12.50"),
                is_available=True,
                restaurant_id=3,
            )

    class Session:
        def __init__(self, store):
            self.store = store
            self.order = None

        async def scalar(self, _statement):
            if self.store.read_count < 2:
                self.store.read_count += 1
                if self.store.read_count == 2:
                    self.store.readers_ready.set()
                await self.store.readers_ready.wait()
            return self.store.order

        async def execute(self, _statement):
            return FakeResult([self.store.menu_item])

        async def get(self, _model, _item_id):
            return SimpleNamespace(latitude=None, longitude=None)

        def add(self, entity):
            if entity.__class__.__name__ == "Order":
                self.order = entity

        def add_all(self, _entities):
            pass

        async def flush(self):
            self.order.id = 43
            self.order.public_id = uuid4()
            self.order.status = "PLACED"

        async def commit(self):
            async with self.store.commit_lock:
                if self.store.order is not None:
                    raise IntegrityError("insert order", {}, RuntimeError("unique violation"))
                self.store.order = self.order
                self.store.commits += 1

        async def refresh(self, _entity):
            pass

        async def rollback(self):
            pass

    payload = ApiOrderCreate(
        restaurant_id=3,
        delivery_address="12 Test Street",
        items=[OrderItemInput(menu_item_id=8, quantity=1)],
    )
    store = SharedStore()
    results = await asyncio.gather(
        create_order(payload, "shared-key", {"sub": "15"}, Session(store)),
        create_order(payload, "shared-key", {"sub": "15"}, Session(store)),
    )

    assert results[0] == results[1]
    assert store.commits == 1


@pytest.mark.asyncio
async def test_support_delay_tool_uses_database_order_state():
    order = SimpleNamespace(
        id=42,
        status="PLACED",
        updated_at=datetime.now(timezone.utc) - timedelta(minutes=20),
        customer_id=15,
        restaurant_id=3,
        rider_id=None,
    )

    class FakeSupportDatabase:
        async def scalar(self, _statement):
            return order

    result = await _run_support_tool(
        "classify_order_delay",
        {"order_id": "42"},
        FakeSupportDatabase(),
        {"sub": "15", "role": "customer"},
    )
    assert result["delayed"] is True
    assert result["reason"] == "awaiting restaurant acceptance"


@pytest.mark.asyncio
async def test_support_endpoint_runs_genai_database_tool_call(monkeypatch):
    order = SimpleNamespace(
        id=42,
        status="ACCEPTED",
        updated_at=datetime.now(timezone.utc),
        customer_id=15,
        restaurant_id=3,
        rider_id=None,
    )

    class FakeDatabase:
        async def scalar(self, _statement):
            return order

    class FakeChat:
        def __init__(self):
            self.calls = 0

        async def send_message(self, _message):
            self.calls += 1
            if self.calls == 1:
                return SimpleNamespace(
                    function_calls=[
                        SimpleNamespace(
                            name="get_order_status",
                            args={"order_id": "42"},
                            id="call-1",
                        )
                    ],
                    text=None,
                )
            return SimpleNamespace(function_calls=[], text="The order is accepted.")

    chat = FakeChat()

    class FakeClient:
        def __init__(self, api_key):
            self.aio = SimpleNamespace(
                chats=SimpleNamespace(create=lambda **_kwargs: chat),
                aclose=self._aclose,
            )

        async def _aclose(self):
            pass

    monkeypatch.setattr(settings, "GEMINI_API_KEY", "test-key")
    monkeypatch.setattr("App.api.support.genai.Client", FakeClient)

    response = await ask_support(
        SupportAskInput(question="Where is my order?", order_id="42"),
        {"sub": "15", "role": "customer"},
        FakeDatabase(),
    )
    assert response["answer"] == "The order is accepted."
    assert response["tools_used"] == ["get_order_status"]
