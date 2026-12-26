import hashlib
import hmac
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4

import pytest
from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient

from App.api.router import verify_webhook_signature
from connectionDB import settings
from main import app
from module.dispatch import DispatchOffer
from module.restaurant import Order
from service.location import estimate_eta_minutes, get_nearest_online_riders, haversine_km
from service.order_state import validate_transition
from service.support import classify_delay_reason


class _FakeGeoRedis:
    def __init__(self, geo_rows, active_ids: set[str]):
        self.geo_rows = geo_rows
        self.active_ids = active_ids
        self.removed = []

    async def geosearch(self, **_kwargs):
        return self.geo_rows

    async def exists(self, key: str) -> int:
        rid = key.split(":")[-1]
        return 1 if rid in self.active_ids else 0

    async def zrem(self, key: str, *members):
        self.removed.append((key, members))


def test_webhook_hmac_verification():
    body = b'{"event_id":"evt_1","event_type":"payment.succeeded"}'
    secret = "whsec_aiopen_r2_test"
    valid_sig = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()

    assert verify_webhook_signature(body, valid_sig, secret) is True
    assert verify_webhook_signature(body, f"sha256={valid_sig}", secret) is True
    assert verify_webhook_signature(body, "bad-signature", secret) is False
    assert verify_webhook_signature(body, None, secret) is False


def test_canonical_order_state_machine():
    validate_transition("PLACED", "ACCEPTED")
    validate_transition("ACCEPTED", "READY")
    validate_transition("READY", "PICKED_UP")
    validate_transition("PICKED_UP", "DELIVERED")

    with pytest.raises(HTTPException) as exc:
        validate_transition("PLACED", "DELIVERED")
    assert exc.value.status_code == 409


@pytest.mark.asyncio
async def test_redis_geo_filters_expired_60s_riders():
    redis = _FakeGeoRedis(
        geo_rows=[("1", 0.5), ("2", 1.2), ("3", 2.0)],
        active_ids={"1", "3"},
    )
    online = await get_nearest_online_riders(redis, lat=13.08, lng=80.27)
    assert online == [(1, 0.5), (3, 2.0)]
    assert redis.removed == [("riders:geo", ("2",))]


def test_eta_estimation():
    dist = haversine_km(13.0827, 80.2707, 13.0827, 80.2707)
    assert dist == 0
    assert estimate_eta_minutes(dist) == 1
    assert estimate_eta_minutes(5.0, speed_kmh=30.0) == 10


def test_support_delay_reason_classification():
    placed = Order(
        id=1,
        public_id=uuid4(),
        customer_id=1,
        restaurant_id=1,
        status="PLACED",
        total_amount=Decimal("100.00"),
        delivery_address="A",
        created_at=datetime.now(timezone.utc),
    )
    assert classify_delay_reason({"order": placed, "offers": []}) == "WAITING_PAYMENT"

    placed.status = "READY"
    placed.rider_id = None
    assert classify_delay_reason({"order": placed, "offers": []}) == "NO_RIDER_AVAILABLE"

    expired_offer = DispatchOffer(
        id=1,
        order_id=1,
        rider_id=1,
        status="expired",
        expires_at=datetime.now(timezone.utc) - timedelta(seconds=10),
    )
    assert classify_delay_reason({"order": placed, "offers": [expired_offer]}) == "OFFER_TIMEOUT"


@pytest.mark.asyncio
async def test_eval_actors_disabled_by_default_and_uniform_error():
    old = settings.EVAL_MODE
    settings.EVAL_MODE = False
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.post("/api/eval/actors", json={})
            assert resp.status_code == 403
            body = resp.json()
            assert body["detail"] == "Eval mode is disabled"
            assert body["error"]["code"] == 403
            assert body["error"]["message"] == "Eval mode is disabled"
    finally:
        settings.EVAL_MODE = old
