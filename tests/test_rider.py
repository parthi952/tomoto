import pytest
from httpx import ASGITransport, AsyncClient
from main import app


@pytest.mark.asyncio
async def test_rider_profile_requires_auth():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        res = await client.get("/rider/me")
        assert res.status_code == 401


@pytest.mark.asyncio
async def test_rider_availability_requires_auth():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        res = await client.patch("/rider/availability", json={"is_available": True})
        assert res.status_code == 401


@pytest.mark.asyncio
async def test_rider_orders_requires_auth():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        res = await client.get("/rider/orders")
        assert res.status_code == 401
