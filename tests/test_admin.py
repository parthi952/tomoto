import pytest
from httpx import ASGITransport, AsyncClient
from main import app


@pytest.mark.asyncio
async def test_admin_requires_auth():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        res = await client.get("/admin/me")
        assert res.status_code == 401


@pytest.mark.asyncio
async def test_admin_restaurants_requires_auth():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        res = await client.get("/admin/restaurants")
        assert res.status_code == 401


@pytest.mark.asyncio
async def test_admin_riders_requires_auth():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        res = await client.get("/admin/riders/available")
        assert res.status_code == 401
