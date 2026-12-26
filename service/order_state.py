import math
from typing import Literal
from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from module.restaurant import Order, Restaurant
from module.rider import Rider
from service.websoket import manager

OrderStatus = Literal["PLACED", "ACCEPTED", "READY", "PICKED_UP", "DELIVERED", "CANCELLED"]

LEGACY_STATUS_MAP = {
    "pending": "PLACED",
    "placed": "PLACED",
    "confirmed": "ACCEPTED",
    "accepted": "ACCEPTED",
    "preparing": "ACCEPTED",
    "ready": "READY",
    "picked_up": "PICKED_UP",
    "delivered": "DELIVERED",
    "cancelled": "CANCELLED",
}

ALLOWED_TRANSITIONS: dict[str, set[str]] = {
    "PLACED": {"ACCEPTED", "CANCELLED"},
    "ACCEPTED": {"READY", "CANCELLED"},
    "READY": {"PICKED_UP", "CANCELLED"},
    "PICKED_UP": {"DELIVERED"},
    "DELIVERED": set(),
    "CANCELLED": set(),
}

ROLE_ALLOWED_TARGETS: dict[str, set[str]] = {
    "restaurant": {"ACCEPTED", "READY", "CANCELLED"},
    "rider": {"PICKED_UP", "DELIVERED"},
    "admin": {"ACCEPTED", "READY", "PICKED_UP", "DELIVERED", "CANCELLED"},
    "customer": {"CANCELLED"},
}


def normalize_order_status(status: str) -> str:
    normalized = LEGACY_STATUS_MAP.get(status.strip().lower())
    if normalized is None:
        raise HTTPException(status_code=422, detail=f"Unknown order status: {status}")
    return normalized


def validate_transition(current_status: str, new_status: str, role: str) -> None:
    current_status = normalize_order_status(current_status)
    new_status = normalize_order_status(new_status)
    if new_status not in ROLE_ALLOWED_TARGETS.get(role, set()):
        raise HTTPException(
            status_code=403,
            detail=f"Role '{role}' cannot transition order to '{new_status}'",
        )
    if new_status not in ALLOWED_TRANSITIONS.get(current_status, set()):
        raise HTTPException(
            status_code=409,
            detail=f"Invalid state transition from '{current_status}' to '{new_status}'",
        )


def _haversine_km(start_lat: float, start_lng: float, end_lat: float, end_lng: float) -> float:
    radius_km = 6371.0
    lat1, lat2 = math.radians(start_lat), math.radians(end_lat)
    delta_lat = lat2 - lat1
    delta_lng = math.radians(end_lng - start_lng)
    value = (
        math.sin(delta_lat / 2) ** 2
        + math.cos(lat1) * math.cos(lat2) * math.sin(delta_lng / 2) ** 2
    )
    value = min(1.0, max(0.0, value))
    return radius_km * 2 * math.atan2(math.sqrt(value), math.sqrt(1 - value))


async def order_event_payload(order: Order, db: AsyncSession) -> dict:
    status = normalize_order_status(order.status)
    payload = {
        "event": "order.updated",
        "order_id": order.id,
        "order_public_id": order.public_id,
        "status": status,
        "restaurant_id": order.restaurant_id,
        "customer_id": order.customer_id,
        "rider_id": order.rider_id,
        "rider_location": None,
        "eta_minutes": None,
    }
    restaurant = await db.get(Restaurant, order.restaurant_id)
    rider = await db.get(Rider, order.rider_id) if order.rider_id else None
    if rider and rider.current_lat is not None and rider.current_lng is not None:
        payload["rider_location"] = {
            "latitude": float(rider.current_lat),
            "longitude": float(rider.current_lng),
        }

        distance_km = 0.0
        has_destination = False
        if status in {"PICKED_UP", "DELIVERED"}:
            if order.delivery_latitude is not None and order.delivery_longitude is not None:
                has_destination = True
                distance_km = _haversine_km(
                    float(rider.current_lat),
                    float(rider.current_lng),
                    float(order.delivery_latitude),
                    float(order.delivery_longitude),
                )
        elif restaurant and restaurant.latitude is not None and restaurant.longitude is not None:
            has_destination = True
            distance_km = _haversine_km(
                float(rider.current_lat),
                float(rider.current_lng),
                float(restaurant.latitude),
                float(restaurant.longitude),
            )
            if order.delivery_latitude is not None and order.delivery_longitude is not None:
                distance_km += _haversine_km(
                    float(restaurant.latitude),
                    float(restaurant.longitude),
                    float(order.delivery_latitude),
                    float(order.delivery_longitude),
                )
        if has_destination:
            preparation_minutes = 20 if status == "ACCEPTED" else 0
            payload["eta_minutes"] = max(
                1,
                preparation_minutes + math.ceil(distance_km / 25 * 60),
            )
    return payload


async def broadcast_order_event(
    order: Order,
    event: str = "order.updated",
    db: AsyncSession | None = None,
) -> None:
    if db is None:
        payload = {
            "event": event,
            "order_id": order.id,
            "order_public_id": order.public_id,
            "status": normalize_order_status(order.status),
            "restaurant_id": order.restaurant_id,
            "customer_id": order.customer_id,
            "rider_id": order.rider_id,
            "rider_location": None,
            "eta_minutes": None,
        }
    else:
        payload = await order_event_payload(order, db)
        payload["event"] = event
    await manager.broadcast(f"order:{order.id}", payload)
    await manager.broadcast(f"restaurant:{order.restaurant_id}", payload)
    if order.rider_id:
        await manager.broadcast(f"rider:{order.rider_id}", payload)


async def assign_rider_atomic(
    db: AsyncSession,
    order_id: int,
    rider_id: int,
) -> tuple[Order, Rider]:
    order_res = await db.execute(
        select(Order).where(Order.id == order_id).with_for_update(skip_locked=True)
    )
    order = order_res.scalar_one_or_none()
    if not order:
        raise HTTPException(status_code=409, detail="Order not found or locked by another dispatcher")

    if normalize_order_status(order.status) != "READY" or order.rider_id is not None:
        raise HTTPException(status_code=409, detail="Order is not ready or already assigned")

    rider_res = await db.execute(
        select(Rider).where(Rider.id == rider_id).with_for_update(skip_locked=True)
    )
    rider = rider_res.scalar_one_or_none()
    if not rider or not rider.is_available:
        raise HTTPException(status_code=409, detail="Rider not available or locked")

    active_orders = await db.scalar(
        select(func.count(Order.id)).where(
            Order.rider_id == rider.id,
            Order.status.in_(("READY", "PICKED_UP")),
        )
    )
    if (active_orders or 0) >= rider.capacity:
        raise HTTPException(status_code=409, detail="Rider capacity is full")

    order.rider_id = rider.id
    rider.is_available = (active_orders or 0) + 1 < rider.capacity
    await db.commit()
    await db.refresh(order)

    await broadcast_order_event(order, event="order.rider_assigned", db=db)
    return order, rider
