import asyncio
import logging
from dataclasses import dataclass
from typing import Awaitable, Callable
from uuid import uuid4

from redis.asyncio import Redis
from redis.exceptions import RedisError, ResponseError


logger = logging.getLogger(__name__)

DISPATCH_STREAM = "dispatch:orders"
DISPATCH_GROUP = "dispatch-workers"
DISPATCH_EVENT = "order.ready"
PENDING_IDLE_MS = 30_000


@dataclass(frozen=True)
class DispatchJob:
    order_id: int


DispatchHandler = Callable[[DispatchJob], Awaitable[None]]


async def enqueue_order_ready(redis: Redis, order_id: int) -> None:
    await redis.xadd(
        DISPATCH_STREAM,
        {"event": DISPATCH_EVENT, "order_id": str(order_id)},
    )


async def ensure_dispatch_group(redis: Redis) -> None:
    try:
        await redis.xgroup_create(
            name=DISPATCH_STREAM,
            groupname=DISPATCH_GROUP,
            id="0-0",
            mkstream=True,
        )
    except ResponseError as exc:
        if "BUSYGROUP" not in str(exc):
            raise


def _parse_job(fields: dict[str, str], message_id: str) -> DispatchJob | None:
    try:
        order_id = int(fields["order_id"])
    except (KeyError, ValueError):
        logger.error("Discarding malformed dispatch job %s", message_id)
        return None

    if fields.get("event") != DISPATCH_EVENT or order_id < 1:
        logger.error("Discarding unsupported dispatch job %s", message_id)
        return None

    return DispatchJob(order_id=order_id)


async def _handle_message(
    redis: Redis,
    message_id: str,
    fields: dict[str, str],
    handler: DispatchHandler,
) -> None:
    job = _parse_job(fields, message_id)
    if job is None:
        await redis.xack(DISPATCH_STREAM, DISPATCH_GROUP, message_id)
        return

    try:
        await handler(job)
    except Exception:
        logger.exception("Dispatch job %s failed and will be retried", message_id)
        return

    try:
        await redis.xack(DISPATCH_STREAM, DISPATCH_GROUP, message_id)
    except RedisError:
        logger.exception("Could not acknowledge dispatch job %s", message_id)


async def _read_messages(redis: Redis, consumer_name: str):
    _, claimed, _ = await redis.xautoclaim(
        name=DISPATCH_STREAM,
        groupname=DISPATCH_GROUP,
        consumername=consumer_name,
        min_idle_time=PENDING_IDLE_MS,
        start_id="0-0",
        count=1,
    )
    if claimed:
        return [(DISPATCH_STREAM, claimed)]

    return await redis.xreadgroup(
        groupname=DISPATCH_GROUP,
        consumername=consumer_name,
        streams={DISPATCH_STREAM: ">"},
        count=1,
        block=1000,
    )


async def log_dispatch_job(job: DispatchJob) -> None:
    logger.info("Order %s is ready for dispatch", job.order_id)


async def run_dispatch_worker(
    redis: Redis,
    stop_event: asyncio.Event,
    handler: DispatchHandler = log_dispatch_job,
) -> None:
    await ensure_dispatch_group(redis)
    consumer_name = f"dispatch-{uuid4()}"

    while not stop_event.is_set():
        try:
            batches = await _read_messages(redis, consumer_name)
        except RedisError:
            logger.exception("Dispatch queue read failed; retrying")
            await asyncio.sleep(1)
            continue

        for _, messages in batches:
            for message_id, fields in messages:
                await _handle_message(redis, message_id, fields, handler)
