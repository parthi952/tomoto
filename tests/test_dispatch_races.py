import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4

import pytest
from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient

from main import app
from module.dispatch import DispatchOffer
from module.restaurant import Order
from module.rider import Rider
from service.dispatch import accept_dispatch_offer
from service.order_state import assign_rider_atomic


class _ScalarResult:
    def __init__(self, value):
        self._value = value

    def scalar_one_or_none(self):
        return self._value


class _LockingFakeDB:
    def __init__(self, order: Order | None = None, rider: Rider | None = None, offer: DispatchOffer | None = None):
        self.order = order
        self.rider = rider
        self.offer = offer
        self.locked_order = False
        self.locked_offer = False
        self.committed = 0

    async def execute(self, statement):
        sql = str(statement)
        if "FROM dispatch_offers" in sql:
            if self.locked_offer or self.offer is None:
                return _ScalarResult(None)
            return _ScalarResult(self.offer)
        if "UPDATE dispatch_offers" in sql:
            return _ScalarResult(None)
        if "FROM orders" in sql:
            if self.locked_order or self.order is None:
                return _ScalarResult(None)
            return _ScalarResult(self.order)
        if "FROM riders" in sql:
            return _ScalarResult(self.rider)
        return _ScalarResult(None)

    async def commit(self):
        self.committed += 1

    async def refresh(self, _entity):
        pass


@pytest.mark.asyncio
async def test_concurrent_dispatch_requires_auth():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        r1, r2 = await asyncio.gather(
            client.patch("/admin/orders/1/assign-rider/1"),
            client.patch("/admin/orders/1/assign-rider/2"),
        )
        assert r1.status_code == 401
        assert r2.status_code == 401


@pytest.mark.asyncio
async def test_double_assign_race_only_one_wins():
    order = Order(
        id=1,
        public_id=uuid4(),
        customer_id=1,
        restaurant_id=1,
        rider_id=None,
        status="READY",
        total_amount=Decimal("250.00"),
        delivery_address="Test St",
    )
    rider = Rider(
        id=10,
        public_id=uuid4(),
        name="Rider A",
        email="ra@example.com",
        phone="9990001111",
        password_hash="x",
        vehicle_type="bike",
        is_available=True,
        capacity=1,
        active_orders_count=0,
    )
    db = _LockingFakeDB(order=order, rider=rider)

    first_order, first_rider = await assign_rider_atomic(db, order_id=1, rider_id=10)
    assert first_order.rider_id == 10
    assert first_rider.active_orders_count == 1
    assert first_rider.is_available is False

    with pytest.raises(HTTPException) as exc:
        await assign_rider_atomic(db, order_id=1, rider_id=10)
    assert exc.value.status_code == 409


@pytest.mark.asyncio
async def test_assign_rejects_rider_at_capacity():
    order = Order(
        id=2,
        public_id=uuid4(),
        customer_id=1,
        restaurant_id=1,
        rider_id=None,
        status="READY",
        total_amount=Decimal("180.00"),
        delivery_address="Test St",
    )
    rider = Rider(
        id=11,
        public_id=uuid4(),
        name="Full Rider",
        email="fr@example.com",
        phone="9990002222",
        password_hash="x",
        vehicle_type="bike",
        is_available=True,
        capacity=2,
        active_orders_count=2,
    )
    db = _LockingFakeDB(order=order, rider=rider)

    with pytest.raises(HTTPException) as exc:
        await assign_rider_atomic(db, order_id=2, rider_id=11)
    assert exc.value.status_code == 409


@pytest.mark.asyncio
async def test_accept_expired_offer_rejected():
    order = Order(
        id=3,
        public_id=uuid4(),
        customer_id=1,
        restaurant_id=1,
        rider_id=None,
        status="READY",
        total_amount=Decimal("100.00"),
        delivery_address="Test St",
    )
    rider = Rider(
        id=12,
        public_id=uuid4(),
        name="Rider C",
        email="rc@example.com",
        phone="9990003333",
        password_hash="x",
        vehicle_type="bike",
        is_available=True,
        capacity=1,
        active_orders_count=0,
    )
    offer = DispatchOffer(
        id=99,
        order_id=3,
        rider_id=12,
        status="offered",
        expires_at=datetime.now(timezone.utc) - timedelta(seconds=5),
    )
    db = _LockingFakeDB(order=order, rider=rider, offer=offer)

    with pytest.raises(HTTPException) as exc:
        await accept_dispatch_offer(db, rider_id=12, offer_id=99)
    assert exc.value.status_code == 409
    assert offer.status == "expired"


@pytest.mark.asyncio
async def test_accept_offer_wrong_rider_forbidden():
    offer = DispatchOffer(
        id=100,
        order_id=3,
        rider_id=12,
        status="offered",
        expires_at=datetime.now(timezone.utc) + timedelta(seconds=30),
    )
    db = _LockingFakeDB(offer=offer)

    with pytest.raises(HTTPException) as exc:
        await accept_dispatch_offer(db, rider_id=999, offer_id=100)
    assert exc.value.status_code == 403
