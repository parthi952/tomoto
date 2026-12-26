import hashlib
import hmac

import pytest
from httpx import ASGITransport, AsyncClient

from App.api.payments import verify_webhook_signature
from connectionDB import settings
from main import app


def test_webhook_signature_checks_raw_body_hmac():
    body = b'{"event_id":"evt_1","type":"payment.succeeded"}'
    signature = hmac.new(
        settings.PAYMENT_WEBHOOK_SECRET.encode("utf-8"),
        body,
        hashlib.sha256,
    ).hexdigest()

    assert verify_webhook_signature(body, f"sha256={signature}")
    assert not verify_webhook_signature(body, signature)
    assert not verify_webhook_signature(body, "sha256=00")


@pytest.mark.asyncio
async def test_api_routes_exist_and_errors_use_uniform_shape():
    paths = app.openapi()["paths"]
    assert "/api/orders" in paths
    assert "/api/orders/{order_id}/status" in paths
    assert "/api/payments/webhook" in paths
    assert "/api/riders/{rider_id}/offers/{offer_id}/accept" in paths
    assert "/api/support/ask" in paths

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.get("/api/orders/42")

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "HTTP_401"


@pytest.mark.asyncio
async def test_eval_actors_endpoint_is_disabled_without_eval_mode(monkeypatch):
    monkeypatch.setattr(settings, "EVAL_MODE", False)
    payload = {
        "actors": [
            {
                "role": "customer",
                "name": "Test Customer",
                "email": "test.customer@example.com",
                "phone": "9876543210",
                "password": "test-password",
            }
        ]
    }
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.post("/api/eval/actors", json=payload)

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "HTTP_404"
