from datetime import datetime, timezone
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from redis.exceptions import RedisError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from App.api.schemas import RiderLocationInput
from connectionDB import get_db
from middleware.auth import get_current_user
from module.dispatch import DispatchOffer
from module.restaurant import Order
from module.rider import Rider
from service.dispatch import update_rider_location
from service.order_state import broadcast_order_event, normalize_order_status

router = APIRouter(tags=["API Riders"])


async def _get_rider(identifier: str, db: AsyncSession) -> Rider:
    if identifier.isdecimal():
        rider = await db.get(Rider, int(identifier))
    else:
        try:
            public_id = UUID(identifier)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail="Rider not found") from exc
        rider = await db.scalar(select(Rider).where(Rider.public_id == public_id))
    if rider is None:
        raise HTTPException(status_code=404, detail="Rider not found")
    return rider


def _authorize_rider(rider: Rider, user: dict) -> None:
    if user.get("role") != "admin" and (
        user.get("role") != "rider" or rider.id != int(user["sub"])
    ):
        raise HTTPException(status_code=403, detail="You do not have access to this rider")


@router.post("/api/riders/{rider_id}/location")
async def update_location(
    rider_id: str,
    payload: RiderLocationInput,
    request: Request,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    rider = await _get_rider(rider_id, db)
    _authorize_rider(rider, user)

    redis = getattr(request.app.state, "dispatch_redis", None)
    if redis is None:
        raise HTTPException(status_code=503, detail="Location service is unavailable")

    rider.current_lat = payload.latitude
    rider.current_lng = payload.longitude
    rider.last_location_at = datetime.now(timezone.utc)
    await db.commit()
    try:
        await update_rider_location(
            redis,
            rider.id,
            float(payload.latitude),
            float(payload.longitude),
        )
    except RedisError as exc:
        await db.refresh(rider)
        raise HTTPException(status_code=503, detail="Location service is unavailable") from exc

    active_orders = (
        await db.execute(
            select(Order).where(
                Order.rider_id == rider.id,
                Order.status.in_(("READY", "PICKED_UP")),
            )
        )
    ).scalars().all()
    for order in active_orders:
        await broadcast_order_event(order, event="rider.location_updated", db=db)

    return {
        "rider_id": rider.id,
        "latitude": float(payload.latitude),
        "longitude": float(payload.longitude),
        "location_expires_in_seconds": 60,
    }


@router.get("/api/riders/{rider_id}/offers")
async def list_offers(
    rider_id: str,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    rider = await _get_rider(rider_id, db)
    _authorize_rider(rider, user)
    now = datetime.now(timezone.utc)
    offers = (
        await db.execute(
            select(DispatchOffer)
            .where(
                DispatchOffer.rider_id == rider.id,
                DispatchOffer.status == "PENDING",
                DispatchOffer.expires_at > now,
            )
            .order_by(DispatchOffer.created_at)
        )
    ).scalars().all()
    return {
        "offers": [
            {
                "offer_id": str(offer.public_id),
                "order_id": offer.order_id,
            }
            for offer in offers
        ]
    }


@router.post("/api/riders/{rider_id}/offers/{offer_id}/accept")
async def accept_offer(
    rider_id: str,
    offer_id: str,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    rider = await _get_rider(rider_id, db)
    _authorize_rider(rider, user)
    try:
        offer_public_id = UUID(offer_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="Offer not found") from exc

    offer_result = await db.execute(
        select(DispatchOffer)
        .where(
            DispatchOffer.public_id == offer_public_id,
            DispatchOffer.rider_id == rider.id,
        )
    )
    initial_offer = offer_result.scalar_one_or_none()
    if initial_offer is None:
        raise HTTPException(status_code=404, detail="Offer not found")
    order_result = await db.execute(
        select(Order).where(Order.id == initial_offer.order_id).with_for_update()
    )
    order = order_result.scalar_one_or_none()
    offer_result = await db.execute(
        select(DispatchOffer)
        .where(
            DispatchOffer.id == initial_offer.id,
            DispatchOffer.rider_id == rider.id,
        )
        .with_for_update()
    )
    offer = offer_result.scalar_one_or_none()
    if offer is None:
        raise HTTPException(status_code=404, detail="Offer not found")
    now = datetime.now(timezone.utc)
    if offer.status != "PENDING" or offer.expires_at <= now:
        if offer.status == "PENDING":
            offer.status = "EXPIRED"
            await db.commit()
        raise HTTPException(status_code=409, detail="Offer is no longer available")

    if order is None or normalize_order_status(order.status) != "READY" or order.rider_id is not None:
        offer.status = "REJECTED"
        await db.commit()
        raise HTTPException(status_code=409, detail="Order is no longer available")

    rider_result = await db.execute(
        select(Rider).where(Rider.id == rider.id).with_for_update()
    )
    locked_rider = rider_result.scalar_one()
    active_count = await db.scalar(
        select(func.count(Order.id)).where(
            Order.rider_id == locked_rider.id,
            Order.status.in_(("READY", "PICKED_UP")),
        )
    )
    if (active_count or 0) >= locked_rider.capacity:
        await db.rollback()
        raise HTTPException(status_code=409, detail="Rider capacity is full")

    offer.status = "ACCEPTED"
    offer.accepted_at = now
    order.rider_id = locked_rider.id
    locked_rider.is_available = (active_count or 0) + 1 < locked_rider.capacity
    other_offers = (
        await db.execute(
            select(DispatchOffer).where(
                DispatchOffer.order_id == order.id,
                DispatchOffer.id != offer.id,
                DispatchOffer.status == "PENDING",
            ).with_for_update()
        )
    ).scalars().all()
    for other_offer in other_offers:
        other_offer.status = "REJECTED"
    await db.commit()
    await db.refresh(order)
    await broadcast_order_event(order, event="order.rider_assigned", db=db)
    return {
        "offer_id": str(offer.public_id),
        "order_id": order.id,
        "status": normalize_order_status(order.status),
        "rider_id": locked_rider.id,
    }
