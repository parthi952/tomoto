import asyncio
import pytest
from httpx import ASGITransport, AsyncClient
from main import app


@pytest.mark.asyncio
async def test_concurrent_dispatch_requires_auth():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        r1, r2 = await asyncio.gather(
            client.patch("/admin/orders/1/assign-rider/1"),
            client.patch("/admin/orders/1/assign-rider/2"),
        )
        assert r1.status_code == 401
        assert r2.status_code == 401
