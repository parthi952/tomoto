import pytest
from httpx import ASGITransport, AsyncClient
from main import app


@pytest.mark.asyncio
async def test_restaurant_menu_list_requires_auth():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        res = await client.get("/restaurant/menu")
        assert res.status_code == 401


@pytest.mark.asyncio
async def test_restaurant_add_menu_requires_auth():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        res = await client.post(
            "/restaurant/menu",
            json={"name": "Pasta", "price": 10.0},
        )
        assert res.status_code == 401


@pytest.mark.asyncio
async def test_restaurant_orders_requires_auth():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        res = await client.get("/restaurant/orders")
        assert res.status_code == 401
