import asyncio

import pytest
from fastapi import HTTPException
from redis.exceptions import RedisError

from App.restaurant.router import update_order_status
from App.restaurant.schemas.schemas import OrderStatusUpdate
from service.dispatch import (
    DISPATCH_EVENT,
    DISPATCH_GROUP,
    DISPATCH_STREAM,
    DispatchJob,
    run_dispatch_worker,
)


class FakeRedis:
    def __init__(self):
        self.added = []
        self.acknowledged = []
        self.groups = []
        self.messages = [
            (
                DISPATCH_STREAM,
                [("1-0", {"event": DISPATCH_EVENT, "order_id": "42"})],
            )
        ]
        self.fail_enqueue = False

    async def xadd(self, stream, fields):
        if self.fail_enqueue:
            raise RedisError("redis unavailable")
        self.added.append((stream, fields))

    async def xgroup_create(self, **kwargs):
        self.groups.append(kwargs)

    async def xautoclaim(self, **kwargs):
        return "0-0", [], []

    async def xreadgroup(self, **kwargs):
        if self.messages:
            return [self.messages.pop(0)]
        return []

    async def xack(self, stream, group, message_id):
        self.acknowledged.append((stream, group, message_id))


class FakeOrder:
    id = 42
    public_id = "order-public-id"
    customer_id = 9
    restaurant_id = 7
    rider_id = None
    status = "preparing"


class FakeDatabase:
    def __init__(self, order):
        self.order = order
        self.commits = 0

    async def get(self, model, order_id, **kwargs):
        return self.order

    async def commit(self):
        self.commits += 1


class FakeRequest:
    def __init__(self, redis):
        self.app = type("FakeApp", (), {"state": type("State", (), {"dispatch_redis": redis})()})()


@pytest.mark.asyncio
async def test_ready_status_enqueues_work_without_processing_it():
    redis = FakeRedis()
    db = FakeDatabase(FakeOrder())
    request = FakeRequest(redis)
    user = {"sub": "7"}

    result = await update_order_status(
        42,
        OrderStatusUpdate(status="ready"),
        request,
        user,
        db,
    )

    assert result["status"] == "READY"
    assert db.commits == 1
    assert redis.added == [
        (DISPATCH_STREAM, {"event": DISPATCH_EVENT, "order_id": "42"})
    ]


@pytest.mark.asyncio
async def test_ready_status_reports_queue_failure():
    redis = FakeRedis()
    redis.fail_enqueue = True
    db = FakeDatabase(FakeOrder())

    with pytest.raises(HTTPException) as error:
        await update_order_status(
            42,
            OrderStatusUpdate(status="ready"),
            FakeRequest(redis),
            {"sub": "7"},
            db,
        )

    assert error.value.status_code == 503
    assert db.commits == 1


@pytest.mark.asyncio
async def test_worker_handles_and_acknowledges_streamed_job():
    redis = FakeRedis()
    stop_event = asyncio.Event()
    processed = []

    async def handler(job: DispatchJob):
        processed.append(job)
        stop_event.set()

    await run_dispatch_worker(redis, stop_event, handler)

    assert processed == [DispatchJob(order_id=42)]
    assert redis.acknowledged == [(DISPATCH_STREAM, DISPATCH_GROUP, "1-0")]
