import pytest
from httpx import ASGITransport, AsyncClient
from main import app


@pytest.mark.asyncio
async def test_customer_orders_requires_auth():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        res = await client.get("/customer/orders")
        assert res.status_code == 401


@pytest.mark.asyncio
async def test_customer_place_order_requires_auth():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        res = await client.post(
            "/customer/orders",
            json={"restaurant_id": 1, "delivery_address": "12 MG Road", "items": [{"menu_item_id": 1, "quantity": 1}]},
        )
        assert res.status_code == 401


@pytest.mark.asyncio
async def test_customer_profile_requires_auth():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        res = await client.get("/customer/me")
        assert res.status_code == 401
