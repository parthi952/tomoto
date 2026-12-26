from typing import Literal
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from module.restaurant import Order
from module.rider import Rider
from service.websoket import manager

OrderStatus = Literal[
    "pending",
    "confirmed",
    "preparing",
    "ready",
    "rider_assigned",
    "picked_up",
    "delivered",
    "cancelled",
    "PLACED",
    "ACCEPTED",
    "READY",
    "PICKED_UP",
    "DELIVERED",
    "CANCELLED",
]

CANONICAL_TRANSITIONS: dict[str, set[str]] = {
    "PLACED": {"ACCEPTED", "CANCELLED"},
    "ACCEPTED": {"READY", "CANCELLED"},
    "READY": {"PICKED_UP", "CANCELLED"},
    "PICKED_UP": {"DELIVERED"},
    "DELIVERED": set(),
    "CANCELLED": set(),
}

ALLOWED_TRANSITIONS: dict[str, set[str]] = {
    # Legacy lowercase flow
    "pending": {"confirmed", "cancelled"},
    "confirmed": {"preparing", "cancelled"},
    "preparing": {"ready", "cancelled"},
    "ready": {"picked_up", "cancelled"},
    "picked_up": {"delivered"},
    "delivered": set(),
    "cancelled": set(),
    # Canonical uppercase flow
    **CANONICAL_TRANSITIONS,
}

ROLE_ALLOWED_TARGETS: dict[str, set[str]] = {
    "restaurant": {"confirmed", "preparing", "ready", "cancelled", "ACCEPTED", "READY", "CANCELLED"},
    "rider": {"picked_up", "delivered", "PICKED_UP", "DELIVERED"},
    "admin": {
        "rider_assigned",
        "cancelled",
        "PLACED",
        "ACCEPTED",
        "READY",
        "PICKED_UP",
        "DELIVERED",
        "CANCELLED",
    },
    "customer": {"cancelled", "CANCELLED"},
}

READY_STATUSES = {"ready", "READY"}
ACTIVE_DELIVERY_STATUSES = {"ready", "READY", "picked_up", "PICKED_UP", "rider_assigned"}


def validate_transition(current_status: str, new_status: str, role: str | None = None) -> None:
    if role is not None and new_status not in ROLE_ALLOWED_TARGETS.get(role, set()):
        raise HTTPException(
            status_code=403,
            detail=f"Role '{role}' cannot transition order to '{new_status}'",
        )
    if new_status not in ALLOWED_TRANSITIONS.get(current_status, set()):
        raise HTTPException(
            status_code=409,
            detail=f"Invalid state transition from '{current_status}' to '{new_status}'",
        )


def is_ready_status(status: str) -> bool:
    return status in READY_STATUSES


async def broadcast_order_event(
    order: Order,
    event: str = "order.updated",
    extra: dict | None = None,
) -> None:
    rider_id = getattr(order, "rider_id", None)
    public_id = getattr(order, "public_id", None)
    payload = {
        "event": event,
        "order_id": order.id,
        "order_public_id": str(public_id) if public_id is not None else None,
        "status": order.status,
        "restaurant_id": order.restaurant_id,
        "customer_id": getattr(order, "customer_id", None),
        "rider_id": rider_id,
        "eta_minutes": getattr(order, "eta_minutes", None),
    }
    if extra:
        payload.update(extra)
    await manager.broadcast(f"order:{order.id}", payload)
    await manager.broadcast(f"restaurant:{order.restaurant_id}", payload)
    if rider_id:
        await manager.broadcast(f"rider:{rider_id}", payload)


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
        raise HTTPException(
            status_code=409,
            detail="Order not found or locked by another dispatcher",
        )

    if order.status not in READY_STATUSES or order.rider_id is not None:
        raise HTTPException(
            status_code=409,
            detail="Order is not ready or already assigned",
        )

    rider_res = await db.execute(
        select(Rider).where(Rider.id == rider_id).with_for_update(skip_locked=True)
    )
    rider = rider_res.scalar_one_or_none()
    if not rider or not rider.is_available:
        raise HTTPException(status_code=409, detail="Rider not available or locked")

    capacity = getattr(rider, "capacity", 1) or 1
    active_count = getattr(rider, "active_orders_count", 0) or 0
    if active_count >= capacity:
        raise HTTPException(status_code=409, detail="Rider has reached maximum order capacity")

    order.rider_id = rider.id
    rider.active_orders_count = active_count + 1
    rider.is_available = rider.active_orders_count < capacity
    await db.commit()
    await db.refresh(order)

    await broadcast_order_event(order, event="order.rider_assigned")
    return order, rider
