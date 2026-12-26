import asyncio
import hashlib
import json
import logging
from decimal import Decimal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import StreamingResponse
from redis.exceptions import RedisError
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from App.api.schemas import ApiOrderCreate, ApiOrderOut, OrderStatusInput
from connectionDB import AsyncSessionLocal, get_db
from middleware.auth import get_current_user, require_customer
from module.dispatch import DispatchOffer
from module.customer import Customer
from module.restaurant import MenuItem, Order, OrderItem
from module.rider import Rider
from service.dispatch import enqueue_order_ready, enqueue_waiting_orders
from service.order_state import (
    normalize_order_status,
    order_event_payload,
    validate_transition,
)
from service.websoket import manager

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/orders", tags=["API Orders"])


async def get_order_by_identifier(
    identifier: str,
    db: AsyncSession,
    lock: bool = False,
) -> Order:
    if identifier.isdecimal():
        query = select(Order).where(Order.id == int(identifier))
    else:
        try:
            public_id = UUID(identifier)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail="Order not found") from exc
        query = select(Order).where(Order.public_id == public_id)
    if lock:
        query = query.with_for_update()
    order = await db.scalar(query)
    if order is None:
        raise HTTPException(status_code=404, detail="Order not found")
    return order


def authorize_order_access(order: Order, user: dict) -> None:
    role = user.get("role")
    actor_id = int(user["sub"])
    owner_id = {
        "customer": order.customer_id,
        "restaurant": order.restaurant_id,
        "rider": order.rider_id,
    }.get(role)
    if role != "admin" and owner_id != actor_id:
        raise HTTPException(status_code=403, detail="You do not have access to this order")


def _request_hash(payload: ApiOrderCreate) -> str:
    encoded = json.dumps(
        payload.model_dump(mode="json"),
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _order_response(order: Order) -> ApiOrderOut:
    return ApiOrderOut(
        id=order.id,
        status=normalize_order_status(order.status),
        total=str(order.total_amount),
    )


def _resolve_idempotent_order(order: Order, request_hash: str) -> ApiOrderOut:
    if order.idempotency_request_hash != request_hash:
        raise HTTPException(
            status_code=409,
            detail="Idempotency-Key was already used with a different order request",
        )
    return _order_response(order)


@router.post("", response_model=ApiOrderOut, status_code=201)
async def create_order(
    payload: ApiOrderCreate,
    idempotency_key: str = Header(
        ...,
        alias="Idempotency-Key",
        min_length=1,
        max_length=255,
    ),
    user: dict = Depends(require_customer),
    db: AsyncSession = Depends(get_db),
):
    customer_id = int(user["sub"])
    request_hash = _request_hash(payload)
    existing = await db.scalar(
        select(Order).where(
            Order.customer_id == customer_id,
            Order.idempotency_key == idempotency_key,
        )
    )
    if existing:
        return _resolve_idempotent_order(existing, request_hash)

    item_ids = {item.menu_item_id for item in payload.items}
    menu_items = (
        await db.execute(
            select(MenuItem).where(
                MenuItem.id.in_(item_ids),
                MenuItem.restaurant_id == payload.restaurant_id,
                MenuItem.is_available.is_(True),
            )
        )
    ).scalars().all()
    menu_by_id = {item.id: item for item in menu_items}
    if len(menu_by_id) != len(item_ids):
        raise HTTPException(status_code=400, detail="One or more menu items are unavailable")

    customer = await db.get(Customer, customer_id)
    if customer is None:
        raise HTTPException(status_code=404, detail="Customer not found")
    total = sum(
        (menu_by_id[item.menu_item_id].price * item.quantity for item in payload.items),
        Decimal("0.00"),
    )
    order = Order(
        customer_id=customer_id,
        restaurant_id=payload.restaurant_id,
        total_amount=total,
        delivery_address=payload.delivery_address,
        delivery_latitude=payload.delivery_latitude
        if payload.delivery_latitude is not None
        else customer.latitude if customer else None,
        delivery_longitude=payload.delivery_longitude
        if payload.delivery_longitude is not None
        else customer.longitude if customer else None,
        idempotency_key=idempotency_key,
        idempotency_request_hash=request_hash,
    )
    db.add(order)
    try:
        await db.flush()
        db.add_all(
            [
                OrderItem(
                    order_id=order.id,
                    menu_item_id=item.menu_item_id,
                    quantity=item.quantity,
                    unit_price=menu_by_id[item.menu_item_id].price,
                )
                for item in payload.items
            ]
        )
        await db.commit()
        await db.refresh(order)
    except IntegrityError:
        await db.rollback()
        existing = await db.scalar(
            select(Order).where(
                Order.customer_id == customer_id,
                Order.idempotency_key == idempotency_key,
            )
        )
        if existing is None:
            raise
        return _resolve_idempotent_order(existing, request_hash)
    return _order_response(order)


@router.get("/{order_id}")
async def read_order(
    order_id: str,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    order = await get_order_by_identifier(order_id, db)
    authorize_order_access(order, user)
    items = (
        await db.execute(
            select(OrderItem.menu_item_id, OrderItem.quantity, OrderItem.unit_price).where(
                OrderItem.order_id == order.id
            )
        )
    ).mappings().all()
    return {
        "id": order.id,
        "public_id": str(order.public_id),
        "status": normalize_order_status(order.status),
        "total": str(order.total_amount),
        "restaurant_id": order.restaurant_id,
        "customer_id": order.customer_id,
        "rider_id": order.rider_id,
        "delivery_address": order.delivery_address,
        "items": [
            {
                "menu_item_id": item["menu_item_id"],
                "quantity": item["quantity"],
                "unit_price": str(item["unit_price"]),
            }
            for item in items
        ],
    }


@router.post("/{order_id}/status")
async def update_order_status(
    order_id: str,
    payload: OrderStatusInput,
    request: Request,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    order = await get_order_by_identifier(order_id, db, lock=True)
    authorize_order_access(order, user)
    target_status = normalize_order_status(payload.status)
    current_status = normalize_order_status(order.status)
    if target_status != current_status:
        validate_transition(current_status, target_status, user["role"])
        order.status = target_status
        rider_capacity_released = (
            target_status in {"DELIVERED", "CANCELLED"} and order.rider_id is not None
        )
        if target_status == "CANCELLED":
            pending_offers = (
                await db.execute(
                    select(DispatchOffer)
                    .where(
                        DispatchOffer.order_id == order.id,
                        DispatchOffer.status == "PENDING",
                    )
                    .with_for_update()
                )
            ).scalars().all()
            for offer in pending_offers:
                offer.status = "REJECTED"
        if target_status in {"DELIVERED", "CANCELLED"} and order.rider_id is not None:
            rider = await db.scalar(
                select(Rider).where(Rider.id == order.rider_id).with_for_update()
            )
            if rider:
                active_orders = await db.scalar(
                    select(func.count(Order.id)).where(
                        Order.rider_id == rider.id,
                        Order.id != order.id,
                        Order.status.in_(("READY", "PICKED_UP")),
                    )
                )
                rider.is_available = (active_orders or 0) < rider.capacity
        await db.commit()
        await db.refresh(order)
    else:
        rider_capacity_released = False

    redis = getattr(request.app.state, "dispatch_redis", None)
    if target_status == "READY":
        if redis is None:
            raise HTTPException(status_code=503, detail="Dispatch queue is unavailable")
        try:
            await enqueue_order_ready(redis, order.id)
        except RedisError as exc:
            logger.exception("Could not queue READY order %s", order.id)
            raise HTTPException(status_code=503, detail="Dispatch queue is unavailable") from exc
    elif rider_capacity_released:
        if redis is None:
            raise HTTPException(status_code=503, detail="Dispatch queue is unavailable")
        try:
            await enqueue_waiting_orders(redis, db)
        except RedisError as exc:
            logger.exception("Could not wake waiting dispatch jobs after order %s", order.id)
            raise HTTPException(status_code=503, detail="Dispatch queue is unavailable") from exc

    from service.order_state import broadcast_order_event

    await broadcast_order_event(order, event="order.status_updated", db=db)
    return _order_response(order)


@router.get("/{order_id}/track")
async def track_order(
    order_id: str,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    order = await get_order_by_identifier(order_id, db)
    authorize_order_access(order, user)
    room = f"order:{order.id}"
    queue = manager.subscribe(room)

    async def events():
        try:
            async with AsyncSessionLocal() as stream_db:
                current = await stream_db.get(Order, order.id)
                if current is None:
                    return
                initial = await order_event_payload(current, stream_db)
            yield f"event: order.updated\ndata: {json.dumps(initial, default=str)}\n\n"
            while True:
                try:
                    message = await asyncio.wait_for(queue.get(), timeout=15)
                except TimeoutError:
                    yield ": keep-alive\n\n"
                    continue
                yield (
                    f"event: {message.get('event', 'order.updated')}\n"
                    f"data: {json.dumps(message, default=str)}\n\n"
                )
        finally:
            manager.unsubscribe(room, queue)

    return StreamingResponse(events(), media_type="text/event-stream")
