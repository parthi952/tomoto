import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Awaitable, Callable
from uuid import uuid4

from redis.asyncio import Redis
from redis.exceptions import RedisError, ResponseError
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from connectionDB import AsyncSessionLocal
from module.dispatch import DispatchOffer
from module.restaurant import Order, Restaurant
from module.rider import Rider

logger = logging.getLogger(__name__)

DISPATCH_STREAM = "dispatch:orders"
DISPATCH_GROUP = "dispatch-workers"
DISPATCH_EVENT = "order.ready"
PENDING_IDLE_MS = 30_000
RIDER_GEO_KEY = "riders:locations"
DISPATCH_RETRY_KEY = "dispatch:retries"
RIDER_LOCATION_TTL_SECONDS = 60
OFFER_TTL_SECONDS = 30
MAX_DISPATCH_CANDIDATES = 100


@dataclass(frozen=True)
class DispatchJob:
    order_id: int


DispatchHandler = Callable[[DispatchJob], Awaitable[None]]


async def enqueue_order_ready(redis: Redis, order_id: int) -> None:
    await redis.xadd(
        DISPATCH_STREAM,
        {"event": DISPATCH_EVENT, "order_id": str(order_id)},
    )


async def enqueue_waiting_orders(
    redis: Redis,
    db: AsyncSession,
    limit: int = MAX_DISPATCH_CANDIDATES,
    offset: int = 0,
) -> int:
    order_ids = (
        await db.execute(
            select(Order.id)
            .where(Order.status == "READY", Order.rider_id.is_(None))
            .order_by(Order.created_at, Order.id)
            .limit(limit)
            .offset(offset)
        )
    ).scalars().all()
    if not order_ids:
        return 0
    pipeline = redis.pipeline(transaction=False)
    for order_id in order_ids:
        pipeline.xadd(
            DISPATCH_STREAM,
            {"event": DISPATCH_EVENT, "order_id": str(order_id)},
        )
    await pipeline.execute()
    return len(order_ids)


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


async def update_rider_location(redis: Redis, rider_id: int, latitude: float, longitude: float) -> bool:
    was_online = bool(await redis.exists(f"rider:location:{rider_id}"))
    pipeline = redis.pipeline(transaction=True)
    pipeline.geoadd(RIDER_GEO_KEY, [longitude, latitude, str(rider_id)])
    pipeline.set(
        f"rider:location:{rider_id}",
        "1",
        ex=RIDER_LOCATION_TTL_SECONDS,
    )
    await pipeline.execute()
    return not was_online


async def online_rider_ids(redis: Redis) -> set[int]:
    members = await redis.zrange(RIDER_GEO_KEY, 0, -1)
    if not members:
        return set()
    keys = [f"rider:location:{member}" for member in members]
    online = await redis.mget(keys)
    result = set()
    offline_members = []
    for member, heartbeat in zip(members, online):
        if heartbeat is None:
            offline_members.append(member)
            continue
        try:
            result.add(int(member))
        except ValueError:
            logger.warning("Ignoring invalid rider GEO member %r", member)
            offline_members.append(member)
    if offline_members:
        await redis.zrem(RIDER_GEO_KEY, *offline_members)
    return result


async def _geo_candidates(redis: Redis, restaurant: Restaurant) -> list[int]:
    if restaurant.latitude is None or restaurant.longitude is None:
        return []
    results = await redis.geosearch(
        RIDER_GEO_KEY,
        longitude=float(restaurant.longitude),
        latitude=float(restaurant.latitude),
        radius=20,
        unit="km",
        sort="ASC",
        count=MAX_DISPATCH_CANDIDATES,
        withdist=True,
    )
    candidates = []
    for result in results:
        member = result[0] if isinstance(result, (tuple, list)) else result
        try:
            candidates.append((int(member), str(member)))
        except (TypeError, ValueError):
            continue
    if not candidates:
        return []
    heartbeats = await redis.mget(
        [f"rider:location:{redis_member}" for _, redis_member in candidates]
    )
    candidate_ids = []
    stale_members = []
    for (rider_id, redis_member), heartbeat in zip(candidates, heartbeats):
        if heartbeat is None:
            stale_members.append(redis_member)
        else:
            candidate_ids.append(rider_id)
    if stale_members:
        await redis.zrem(RIDER_GEO_KEY, *stale_members)
    return candidate_ids


async def dispatch_order(redis: Redis, order_id: int) -> bool | None:
    async with AsyncSessionLocal() as db:
        order = await db.get(Order, order_id)
        if order is None or order.status != "READY" or order.rider_id is not None:
            return False
        restaurant = await db.get(Restaurant, order.restaurant_id)
        if restaurant is None:
            logger.error("Cannot dispatch order %s: restaurant does not exist", order_id)
            return False

        candidate_ids = await _geo_candidates(redis, restaurant)
        if not candidate_ids:
            logger.info("No online rider is near READY order %s", order_id)
            return None

        result = await db.execute(
            select(Order)
            .where(Order.id == order_id)
            .with_for_update(skip_locked=True)
        )
        locked_order = result.scalar_one_or_none()
        if locked_order is None or locked_order.status != "READY" or locked_order.rider_id is not None:
            return False

        now = datetime.now(timezone.utc)
        pending_offer_result = await db.execute(
            select(DispatchOffer)
            .where(
                DispatchOffer.order_id == order_id,
                DispatchOffer.status == "PENDING",
            )
            .with_for_update()
        )
        pending_offers = pending_offer_result.scalars().all()
        if any(offer.expires_at > now for offer in pending_offers):
            return False
        for offer in pending_offers:
            offer.status = "EXPIRED"
        if pending_offers:
            await db.commit()

        already_offered = set(
            (
                await db.scalars(
                    select(DispatchOffer.rider_id).where(
                        DispatchOffer.order_id == order_id,
                    )
                )
            ).all()
        )
        candidate_ids = [rider_id for rider_id in candidate_ids if rider_id not in already_offered]
        if not candidate_ids:
            return None

        riders_result = await db.execute(
            select(Rider)
            .where(
                Rider.id.in_(candidate_ids),
                Rider.is_available.is_(True),
            )
            .order_by(Rider.id)
            .with_for_update(skip_locked=True)
        )
        riders = {rider.id: rider for rider in riders_result.scalars().all()}
        if not riders:
            return None

        active_counts = dict(
            (
                await db.execute(
                    select(Order.rider_id, func.count(Order.id))
                    .where(
                        Order.rider_id.in_(list(riders)),
                        Order.status.in_(("READY", "PICKED_UP")),
                    )
                    .group_by(Order.rider_id)
                )
            ).all()
        )
        pending_rider_ids = set(
            (
                await db.scalars(
                    select(DispatchOffer.rider_id).where(
                        DispatchOffer.rider_id.in_(list(riders)),
                        DispatchOffer.status == "PENDING",
                        DispatchOffer.expires_at > datetime.now(timezone.utc),
                    )
                )
            ).all()
        )

        chosen = None
        for rider_id in candidate_ids:
            rider = riders.get(rider_id)
            if rider is None or rider_id in pending_rider_ids:
                continue
            if active_counts.get(rider_id, 0) < rider.capacity:
                chosen = rider
                break
        if chosen is None:
            return None

        offer_count = await db.scalar(
            select(func.count(DispatchOffer.id)).where(DispatchOffer.order_id == order_id)
        )
        offer = DispatchOffer(
            order_id=order_id,
            rider_id=chosen.id,
            attempt=(offer_count or 0) + 1,
            status="PENDING",
            expires_at=now + timedelta(seconds=OFFER_TTL_SECONDS),
        )
        db.add(offer)
        try:
            await db.commit()
        except IntegrityError:
            await db.rollback()
            logger.info("Concurrent pending offer already exists for order %s", order_id)
            return False
        except Exception:
            await db.rollback()
            raise
        await db.refresh(offer)

    from service.websoket import manager

    await manager.broadcast(
        f"rider:{chosen.id}",
        {
            "event": "dispatch.offer",
            "offer_id": str(offer.public_id),
            "order_id": order_id,
            "expires_at": offer.expires_at.isoformat(),
        },
    )
    return True


async def _schedule_dispatch_retry(redis: Redis, order_id: int, delay_seconds: int = 10) -> None:
    retry_at = datetime.now(timezone.utc).timestamp() + delay_seconds
    await redis.zadd(DISPATCH_RETRY_KEY, {str(order_id): retry_at})


async def _process_dispatch_retries(redis: Redis) -> None:
    now = datetime.now(timezone.utc).timestamp()
    order_ids = await redis.zrangebyscore(
        DISPATCH_RETRY_KEY,
        min="-inf",
        max=now,
        start=0,
        num=MAX_DISPATCH_CANDIDATES,
    )
    if not order_ids:
        return
    await redis.zrem(DISPATCH_RETRY_KEY, *order_ids)
    for value in order_ids:
        try:
            order_id = int(value)
        except (TypeError, ValueError):
            logger.error("Discarding malformed dispatch retry %r", value)
            continue
        result = await dispatch_order(redis, order_id)
        if result is None:
            await _schedule_dispatch_retry(redis, order_id, delay_seconds=30)


async def expire_dispatch_offers(db: AsyncSession) -> list[int]:
    now = datetime.now(timezone.utc)
    result = await db.execute(
        select(DispatchOffer)
        .where(
            DispatchOffer.status == "PENDING",
            DispatchOffer.expires_at <= now,
        )
        .order_by(DispatchOffer.expires_at)
        .limit(MAX_DISPATCH_CANDIDATES)
        .with_for_update(skip_locked=True)
    )
    expired = result.scalars().all()
    order_ids = set()
    for offer in expired:
        offer.status = "EXPIRED"
        order_ids.add(offer.order_id)
    if expired:
        await db.commit()
    return list(order_ids)


async def _handle_ready_job(redis: Redis, job: DispatchJob) -> None:
    result = await dispatch_order(redis, job.order_id)
    if result is None:
        await _schedule_dispatch_retry(redis, job.order_id)


async def run_dispatch_worker(
    redis: Redis,
    stop_event: asyncio.Event,
    handler: DispatchHandler | None = None,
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
                active_handler = handler
                if active_handler is None:
                    active_handler = lambda job: _handle_ready_job(redis, job)
                await _handle_message(redis, message_id, fields, active_handler)

        if handler is None:
            try:
                async with AsyncSessionLocal() as db:
                    expired_order_ids = await expire_dispatch_offers(db)
                for order_id in expired_order_ids:
                    if await dispatch_order(redis, order_id) is None:
                        await _schedule_dispatch_retry(redis, order_id)
                await _process_dispatch_retries(redis)
            except Exception:
                logger.exception("Could not process expired dispatch offers")
