import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Awaitable, Callable
from uuid import uuid4

from fastapi import HTTPException
from redis.asyncio import Redis
from redis.exceptions import RedisError, ResponseError
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from connectionDB import AsyncSessionLocal, settings
from module.dispatch import DispatchOffer
from module.restaurant import Order, Restaurant
from module.rider import Rider
from service.location import get_nearest_online_riders
from service.order_state import READY_STATUSES, broadcast_order_event
from service.websoket import manager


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


async def dispatch_order_to_nearest_rider(
    db: AsyncSession,
    redis: Redis,
    order_id: int,
    offer_ttl_seconds: int = settings.DISPATCH_OFFER_TTL_SECONDS,
    radius_km: float = settings.RIDER_SEARCH_RADIUS_KM,
) -> DispatchOffer | None:
    now = datetime.now(timezone.utc)

    order_res = await db.execute(
        select(Order).where(Order.id == order_id).with_for_update(skip_locked=True)
    )
    order = order_res.scalar_one_or_none()
    if not order or order.status not in READY_STATUSES or order.rider_id is not None:
        return None

    # Expire overdue offers for this order
    await db.execute(
        update(DispatchOffer)
        .where(
            DispatchOffer.order_id == order_id,
            DispatchOffer.status == "offered",
            DispatchOffer.expires_at <= now,
        )
        .values(status="expired", responded_at=now)
    )

    # Skip if an active unexpired offer already exists
    active_offer = await db.scalar(
        select(DispatchOffer.id).where(
            DispatchOffer.order_id == order_id,
            DispatchOffer.status == "offered",
            DispatchOffer.expires_at > now,
        )
    )
    if active_offer is not None:
        await db.commit()
        return None

    # Riders already offered this order
    prev_rider_ids = set(
        (
            await db.execute(
                select(DispatchOffer.rider_id).where(DispatchOffer.order_id == order_id)
            )
        )
        .scalars()
        .all()
    )

    restaurant = await db.get(Restaurant, order.restaurant_id)
    candidate_ids: list[int] = []
    if restaurant and restaurant.latitude is not None and restaurant.longitude is not None:
        nearest = await get_nearest_online_riders(
            redis=redis,
            lat=float(restaurant.latitude),
            lng=float(restaurant.longitude),
            radius_km=radius_km,
            count=25,
        )
        candidate_ids = [rid for rid, _ in nearest if rid not in prev_rider_ids]

    selected_rider: Rider | None = None
    if candidate_ids:
        for rid in candidate_ids:
            rider_res = await db.execute(
                select(Rider).where(Rider.id == rid).with_for_update(skip_locked=True)
            )
            rider = rider_res.scalar_one_or_none()
            if (
                rider
                and rider.is_available
                and (rider.active_orders_count or 0) < (rider.capacity or 1)
            ):
                selected_rider = rider
                break
    else:
        # Fallback: pick any available DB rider not already offered
        stmt = select(Rider).where(
            Rider.is_available.is_(True),
            Rider.active_orders_count < Rider.capacity,
        )
        if prev_rider_ids:
            stmt = stmt.where(Rider.id.notin_(prev_rider_ids))
        rider_res = await db.execute(stmt.limit(1).with_for_update(skip_locked=True))
        selected_rider = rider_res.scalar_one_or_none()

    if selected_rider is None:
        await db.commit()
        logger.info("No eligible rider found for order %s", order_id)
        return None

    offer = DispatchOffer(
        order_id=order.id,
        rider_id=selected_rider.id,
        status="offered",
        expires_at=now + timedelta(seconds=offer_ttl_seconds),
    )
    db.add(offer)
    await db.commit()
    await db.refresh(offer)

    await manager.broadcast(
        f"rider:{selected_rider.id}",
        {
            "event": "dispatch.offer",
            "offer_id": offer.id,
            "order_id": order.id,
            "expires_at": offer.expires_at.isoformat(),
        },
    )
    logger.info("Created dispatch offer %s for order %s -> rider %s", offer.id, order.id, selected_rider.id)
    return offer


async def sweep_expired_offers(db: AsyncSession, redis: Redis) -> int:
    now = datetime.now(timezone.utc)
    expired_res = await db.execute(
        select(DispatchOffer)
        .where(DispatchOffer.status == "offered", DispatchOffer.expires_at <= now)
        .with_for_update(skip_locked=True)
    )
    expired_offers = list(expired_res.scalars().all())
    if not expired_offers:
        return 0

    order_ids: set[int] = set()
    for offer in expired_offers:
        offer.status = "expired"
        offer.responded_at = now
        order_ids.add(offer.order_id)
    await db.commit()

    for order_id in order_ids:
        await dispatch_order_to_nearest_rider(db, redis, order_id)
    return len(expired_offers)


async def accept_dispatch_offer(
    db: AsyncSession,
    rider_id: int,
    offer_id: int,
) -> tuple[DispatchOffer, Order, Rider]:
    now = datetime.now(timezone.utc)

    offer_res = await db.execute(
        select(DispatchOffer)
        .where(DispatchOffer.id == offer_id)
        .with_for_update(skip_locked=True)
    )
    offer = offer_res.scalar_one_or_none()
    if not offer:
        raise HTTPException(status_code=404, detail="Offer not found or locked")
    if offer.rider_id != rider_id:
        raise HTTPException(status_code=403, detail="Offer does not belong to this rider")
    if offer.status != "offered":
        raise HTTPException(status_code=409, detail=f"Offer is no longer active (status={offer.status})")
    if offer.expires_at <= now:
        offer.status = "expired"
        offer.responded_at = now
        await db.commit()
        raise HTTPException(status_code=409, detail="Offer has expired")

    order_res = await db.execute(
        select(Order).where(Order.id == offer.order_id).with_for_update(skip_locked=True)
    )
    order = order_res.scalar_one_or_none()
    if not order or order.rider_id is not None or order.status not in READY_STATUSES:
        raise HTTPException(status_code=409, detail="Order is not available for assignment")

    rider_res = await db.execute(
        select(Rider).where(Rider.id == rider_id).with_for_update(skip_locked=True)
    )
    rider = rider_res.scalar_one_or_none()
    if not rider or not rider.is_available:
        raise HTTPException(status_code=409, detail="Rider is not available")

    capacity = getattr(rider, "capacity", 1) or 1
    active_count = getattr(rider, "active_orders_count", 0) or 0
    if active_count >= capacity:
        raise HTTPException(status_code=409, detail="Rider has reached maximum order capacity")

    offer.status = "accepted"
    offer.responded_at = now
    order.rider_id = rider.id
    rider.active_orders_count = active_count + 1
    rider.is_available = rider.active_orders_count < capacity

    await db.execute(
        update(DispatchOffer)
        .where(
            DispatchOffer.order_id == order.id,
            DispatchOffer.id != offer.id,
            DispatchOffer.status == "offered",
        )
        .values(status="declined", responded_at=now)
    )

    await db.commit()
    await db.refresh(order)
    await db.refresh(offer)

    await broadcast_order_event(order, event="order.rider_assigned")
    return offer, order, rider


async def log_dispatch_job(job: DispatchJob) -> None:
    logger.info("Order %s is ready for dispatch", job.order_id)


async def run_dispatch_worker(
    redis: Redis,
    stop_event: asyncio.Event,
    handler: DispatchHandler | None = None,
) -> None:
    await ensure_dispatch_group(redis)
    consumer_name = f"dispatch-{uuid4()}"

    async def default_handler(job: DispatchJob) -> None:
        async with AsyncSessionLocal() as db:
            await dispatch_order_to_nearest_rider(db, redis, job.order_id)

    active_handler = handler or default_handler

    while not stop_event.is_set():
        try:
            async with AsyncSessionLocal() as db:
                await sweep_expired_offers(db, redis)
        except Exception:
            logger.exception("Expired offer sweep failed")

        try:
            batches = await _read_messages(redis, consumer_name)
        except RedisError:
            logger.exception("Dispatch queue read failed; retrying")
            await asyncio.sleep(1)
            continue

        for _, messages in batches:
            for message_id, fields in messages:
                await _handle_message(redis, message_id, fields, active_handler)
