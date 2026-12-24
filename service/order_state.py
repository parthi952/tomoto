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
]

ALLOWED_TRANSITIONS: dict[str, set[str]] = {
    "pending": {"confirmed", "cancelled"},
    "confirmed": {"preparing", "cancelled"},
    "preparing": {"ready", "cancelled"},
    "ready": {"picked_up", "cancelled"},
    "picked_up": {"delivered"},
    "delivered": set(),
    "cancelled": set(),
}

ROLE_ALLOWED_TARGETS: dict[str, set[str]] = {
    "restaurant": {"confirmed", "preparing", "ready", "cancelled"},
    "rider": {"picked_up", "delivered"},
    "admin": {"rider_assigned", "cancelled"},
    "customer": {"cancelled"},
}


def validate_transition(current_status: str, new_status: str, role: str) -> None:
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


async def broadcast_order_event(order: Order, event: str = "order.updated") -> None:
    payload = {
        "event": event,
        "order_id": order.id,
        "order_public_id": order.public_id,
        "status": order.status,
        "restaurant_id": order.restaurant_id,
        "customer_id": order.customer_id,
        "rider_id": order.rider_id,
    }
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

    if order.status != "ready" or order.rider_id is not None:
        raise HTTPException(status_code=409, detail="Order is not ready or already assigned")

    rider_res = await db.execute(
        select(Rider).where(Rider.id == rider_id).with_for_update(skip_locked=True)
    )
    rider = rider_res.scalar_one_or_none()
    if not rider or not rider.is_available:
        raise HTTPException(status_code=409, detail="Rider not available or locked")

    order.rider_id = rider.id
    rider.is_available = False
    await db.commit()
    await db.refresh(order)

    await broadcast_order_event(order, event="order.rider_assigned")
    return order, rider
