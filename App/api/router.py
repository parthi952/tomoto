import asyncio
import hashlib
import hmac
import json
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from fastapi.responses import StreamingResponse
from passlib.context import CryptContext
from pydantic import BaseModel, Field
from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from connectionDB import get_db, settings
from middleware.auth import create_access_token
from module.customer import Customer
from module.dispatch import DispatchOffer, Payment, WebhookEvent
from module.restaurant import MenuItem, Order, OrderItem, Restaurant
from module.rider import Rider
from service.dispatch import accept_dispatch_offer, enqueue_order_ready
from service.location import estimate_eta_minutes, haversine_km, update_rider_location
from service.order_state import (
    ACTIVE_DELIVERY_STATUSES,
    broadcast_order_event,
    is_ready_status,
    validate_transition,
)
from service.support import answer_support_question

router = APIRouter(prefix="/api", tags=["Evaluation & Core API"])
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")


# --- Schemas ---


class ApiOrderItemIn(BaseModel):
    menu_item_id: int | None = None
    quantity: int = Field(default=1, ge=1)
    unit_price: Decimal | None = Field(default=None, ge=0)


class ApiOrderCreate(BaseModel):
    customer_id: int | None = None
    restaurant_id: int
    delivery_address: str = "Eval Delivery Address"
    total: Decimal | None = Field(default=None, ge=0)
    items: list[ApiOrderItemIn] = Field(default_factory=list)


class ApiOrderStatusUpdate(BaseModel):
    status: str
    role: str | None = None


class ApiRiderLocationIn(BaseModel):
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)
    is_available: bool | None = None


class EvalCustomerSpec(BaseModel):
    name: str = "Eval Customer"
    email: str | None = None
    phone: str | None = None
    address: str = "Eval Address"
    lat: float | None = None
    lng: float | None = None


class EvalRestaurantSpec(BaseModel):
    name: str = "Eval Restaurant"
    email: str | None = None
    phone: str | None = None
    address: str = "Eval Kitchen Address"
    lat: float | None = None
    lng: float | None = None


class EvalRiderSpec(BaseModel):
    name: str = "Eval Rider"
    email: str | None = None
    phone: str | None = None
    vehicle_type: str = "bike"
    capacity: int = Field(default=1, ge=1)
    lat: float | None = None
    lng: float | None = None


class EvalActorsRequest(BaseModel):
    customers: list[EvalCustomerSpec] = Field(default_factory=list)
    restaurants: list[EvalRestaurantSpec] = Field(default_factory=list)
    riders: list[EvalRiderSpec] = Field(default_factory=list)


class SupportAskRequest(BaseModel):
    order_id: int
    question: str = Field(min_length=1, max_length=2000)


# --- Helpers ---


def verify_webhook_signature(raw_body: bytes, signature: str | None, secret: str) -> bool:
    if not signature:
        return False
    provided = signature.strip()
    if provided.startswith("sha256="):
        provided = provided.split("=", 1)[1]
    expected = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, provided)


def _format_order(order: Order) -> dict[str, Any]:
    return {
        "id": order.id,
        "public_id": str(order.public_id),
        "customer_id": order.customer_id,
        "restaurant_id": order.restaurant_id,
        "rider_id": order.rider_id,
        "status": order.status,
        "total": str(order.total_amount),
        "delivery_address": order.delivery_address,
        "eta_minutes": order.eta_minutes,
        "idempotency_key": order.idempotency_key,
        "created_at": order.created_at.isoformat() if order.created_at else None,
        "updated_at": order.updated_at.isoformat() if order.updated_at else None,
    }


# --- 2.1 POST /api/orders ---


@router.post("/orders", status_code=status.HTTP_201_CREATED)
async def create_order_api(
    payload: ApiOrderCreate,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    db: AsyncSession = Depends(get_db),
):
    if idempotency_key:
        existing = await db.scalar(
            select(Order).where(Order.idempotency_key == idempotency_key)
        )
        if existing:
            return {
                "id": existing.id,
                "status": existing.status,
                "total": str(existing.total_amount),
                "idempotent_replay": True,
            }

    customer_id = payload.customer_id
    if customer_id is None:
        customer_id = await db.scalar(select(Customer.id).limit(1))
    if customer_id is None:
        raise HTTPException(status_code=400, detail="customer_id is required")

    total = Decimal("0.00")
    order_items: list[OrderItem] = []

    if payload.items:
        menu_ids = [item.menu_item_id for item in payload.items if item.menu_item_id is not None]
        menu_map: dict[int, MenuItem] = {}
        if menu_ids:
            rows = (
                await db.execute(select(MenuItem).where(MenuItem.id.in_(menu_ids)))
            ).scalars().all()
            menu_map = {m.id: m for m in rows}
        for item in payload.items:
            if item.menu_item_id is not None and item.menu_item_id in menu_map:
                unit_price = menu_map[item.menu_item_id].price
                order_items.append(
                    OrderItem(
                        menu_item_id=item.menu_item_id,
                        quantity=item.quantity,
                        unit_price=unit_price,
                    )
                )
            elif item.unit_price is not None:
                unit_price = item.unit_price
            else:
                raise HTTPException(status_code=400, detail="Invalid menu_item_id in order items")
            total += unit_price * item.quantity
    elif payload.total is not None:
        total = payload.total

    order = Order(
        customer_id=customer_id,
        restaurant_id=payload.restaurant_id,
        status="PLACED",
        total_amount=total,
        delivery_address=payload.delivery_address,
        idempotency_key=idempotency_key,
    )
    db.add(order)
    try:
        await db.flush()
        for oi in order_items:
            oi.order_id = order.id
            db.add(oi)
        await db.commit()
    except IntegrityError:
        await db.rollback()
        if idempotency_key:
            existing = await db.scalar(
                select(Order).where(Order.idempotency_key == idempotency_key)
            )
            if existing:
                return {
                    "id": existing.id,
                    "status": existing.status,
                    "total": str(existing.total_amount),
                    "idempotent_replay": True,
                }
        raise

    await db.refresh(order)
    await broadcast_order_event(order, event="order.placed")
    return {
        "id": order.id,
        "status": order.status,
        "total": str(order.total_amount),
    }


# --- 2.5 GET /api/orders/{id} ---


@router.get("/orders/{order_id}")
async def get_order_api(order_id: int, db: AsyncSession = Depends(get_db)):
    order = await db.get(Order, order_id)
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    return _format_order(order)


# --- 2.2 POST /api/orders/{id}/status ---


@router.post("/orders/{order_id}/status")
async def update_order_status_api(
    order_id: int,
    payload: ApiOrderStatusUpdate,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    order = await db.get(Order, order_id)
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")

    validate_transition(order.status, payload.status, role=payload.role)
    order.status = payload.status
    await db.commit()
    await db.refresh(order)

    if is_ready_status(order.status):
        redis_client = getattr(request.app.state, "dispatch_redis", None)
        if redis_client is not None:
            try:
                await enqueue_order_ready(redis_client, order.id)
            except RedisError:
                pass

    await broadcast_order_event(order, event="order.status_updated")
    return _format_order(order)


# --- 2.6 GET /api/orders/{id}/track (SSE) ---


@router.get("/orders/{order_id}/track")
async def track_order_sse(
    order_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    order = await db.get(Order, order_id)
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")

    async def event_stream():
        last_snapshot: str | None = None
        for _ in range(60):
            if await request.is_disconnected():
                break
            await db.refresh(order)
            rider = await db.get(Rider, order.rider_id) if order.rider_id else None
            payload = {
                "order_id": order.id,
                "status": order.status,
                "rider_id": order.rider_id,
                "rider_lat": float(rider.current_lat) if rider and rider.current_lat is not None else None,
                "rider_lng": float(rider.current_lng) if rider and rider.current_lng is not None else None,
                "eta_minutes": order.eta_minutes,
            }
            encoded = json.dumps(payload)
            if encoded != last_snapshot:
                last_snapshot = encoded
                yield f"data: {encoded}\n\n"
            if order.status in {"DELIVERED", "delivered", "CANCELLED", "cancelled"}:
                break
            await asyncio.sleep(1)

    return StreamingResponse(event_stream(), media_type="text/event-stream")


# --- 2.3 POST /api/riders/{id}/location ---


@router.post("/riders/{rider_id}/location")
async def update_rider_location_api(
    rider_id: int,
    payload: ApiRiderLocationIn,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    rider = await db.get(Rider, rider_id)
    if not rider:
        raise HTTPException(status_code=404, detail="Rider not found")

    rider.current_lat = Decimal(str(round(payload.lat, 6)))
    rider.current_lng = Decimal(str(round(payload.lng, 6)))
    if payload.is_available is not None:
        rider.is_available = payload.is_available

    redis_client = getattr(request.app.state, "dispatch_redis", None)
    if redis_client is not None:
        try:
            await update_rider_location(
                redis_client,
                rider_id=rider.id,
                lat=payload.lat,
                lng=payload.lng,
                ttl_seconds=settings.RIDER_LOCATION_TTL_SECONDS,
            )
        except RedisError:
            pass

    # Compute dynamic ETA & push live coordinates to active orders assigned to this rider
    active_orders = list(
        (
            await db.execute(
                select(Order).where(
                    Order.rider_id == rider.id,
                    Order.status.in_(ACTIVE_DELIVERY_STATUSES),
                )
            )
        )
        .scalars()
        .all()
    )
    updated_etas: list[dict[str, Any]] = []
    for order in active_orders:
        target_lat: float | None = None
        target_lng: float | None = None
        if order.status in {"PICKED_UP", "picked_up"}:
            customer = await db.get(Customer, order.customer_id)
            if customer and customer.latitude is not None and customer.longitude is not None:
                target_lat = float(customer.latitude)
                target_lng = float(customer.longitude)
        else:
            restaurant = await db.get(Restaurant, order.restaurant_id)
            if restaurant and restaurant.latitude is not None and restaurant.longitude is not None:
                target_lat = float(restaurant.latitude)
                target_lng = float(restaurant.longitude)

        if target_lat is not None and target_lng is not None:
            dist = haversine_km(payload.lat, payload.lng, target_lat, target_lng)
            order.eta_minutes = estimate_eta_minutes(dist)
            updated_etas.append({"order_id": order.id, "eta_minutes": order.eta_minutes})

        await broadcast_order_event(
            order,
            event="rider.location_updated",
            extra={"rider_lat": payload.lat, "rider_lng": payload.lng},
        )

    await db.commit()
    return {
        "rider_id": rider.id,
        "lat": payload.lat,
        "lng": payload.lng,
        "ttl_seconds": settings.RIDER_LOCATION_TTL_SECONDS,
        "updated_orders": updated_etas,
    }


# --- 2.8 GET /api/riders/{id}/offers ---


@router.get("/riders/{rider_id}/offers")
async def get_rider_offers_api(
    rider_id: int,
    db: AsyncSession = Depends(get_db),
):
    now = datetime.now(timezone.utc)
    offers = list(
        (
            await db.execute(
                select(DispatchOffer)
                .where(
                    DispatchOffer.rider_id == rider_id,
                    DispatchOffer.status == "offered",
                    DispatchOffer.expires_at > now,
                )
                .order_by(DispatchOffer.created_at.desc())
            )
        )
        .scalars()
        .all()
    )
    return {
        "offers": [
            {
                "offer_id": o.id,
                "order_id": o.order_id,
                "status": o.status,
                "expires_at": o.expires_at.isoformat(),
            }
            for o in offers
        ]
    }


# --- 2.4 POST /api/riders/{id}/offers/{offerId}/accept ---


@router.post("/riders/{rider_id}/offers/{offer_id}/accept")
async def accept_rider_offer_api(
    rider_id: int,
    offer_id: int,
    db: AsyncSession = Depends(get_db),
):
    offer, order, rider = await accept_dispatch_offer(db, rider_id, offer_id)
    return {
        "offer_id": offer.id,
        "order_id": order.id,
        "rider_id": rider.id,
        "status": order.status,
        "offer_status": offer.status,
    }


# --- 2.9 POST /api/payments/webhook ---


@router.post("/payments/webhook")
async def payment_webhook_api(
    request: Request,
    x_signature: str | None = Header(default=None, alias="X-Signature"),
    x_webhook_signature: str | None = Header(default=None, alias="X-Webhook-Signature"),
    db: AsyncSession = Depends(get_db),
):
    raw_body = await request.body()
    signature = x_signature or x_webhook_signature
    if not verify_webhook_signature(raw_body, signature, settings.WEBHOOK_SECRET):
        raise HTTPException(status_code=401, detail="Invalid webhook signature")

    try:
        data = json.loads(raw_body.decode("utf-8"))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Invalid JSON payload") from exc

    event_id = str(data.get("event_id") or data.get("id") or "")
    event_type = str(data.get("event_type") or data.get("type") or "")
    if not event_id or not event_type:
        raise HTTPException(status_code=400, detail="event_id and event_type are required")

    existing_event = await db.scalar(
        select(WebhookEvent.id).where(WebhookEvent.event_id == event_id)
    )
    if existing_event is not None:
        return {"status": "ignored", "reason": "duplicate_event", "event_id": event_id}

    webhook_event = WebhookEvent(
        event_id=event_id,
        event_type=event_type,
        payload=raw_body.decode("utf-8"),
    )
    db.add(webhook_event)

    order_status_after: str | None = None
    if event_type == "payment.succeeded":
        payload_data = data.get("data") if isinstance(data.get("data"), dict) else data
        order_id = payload_data.get("order_id")
        provider_payment_id = str(payload_data.get("payment_id") or event_id)
        amount_val = Decimal(str(payload_data.get("amount", "0.00")))

        if order_id is not None:
            order = await db.get(Order, int(order_id))
            if order:
                existing_payment = await db.scalar(
                    select(Payment.id).where(Payment.provider_payment_id == provider_payment_id)
                )
                if existing_payment is None:
                    db.add(
                        Payment(
                            order_id=order.id,
                            provider_payment_id=provider_payment_id,
                            amount=amount_val,
                            status="succeeded",
                        )
                    )
                if order.status in {"PLACED", "pending"}:
                    order.status = "ACCEPTED" if order.status == "PLACED" else "confirmed"
                    order_status_after = order.status
                    await db.commit()
                    await db.refresh(order)
                    await broadcast_order_event(order, event="order.payment_succeeded")
                    return {
                        "status": "processed",
                        "event_id": event_id,
                        "order_id": order.id,
                        "order_status": order_status_after,
                    }

    await db.commit()
    return {"status": "processed", "event_id": event_id, "order_status": order_status_after}


# --- 2.7 POST /api/eval/actors ---


@router.post("/eval/actors", status_code=status.HTTP_201_CREATED)
async def create_eval_actors(
    payload: EvalActorsRequest,
    db: AsyncSession = Depends(get_db),
):
    if not settings.EVAL_MODE:
        raise HTTPException(status_code=403, detail="Eval mode is disabled")

    password_hash = pwd_context.hash("eval-password-123")
    created_customers: list[dict[str, Any]] = []
    created_restaurants: list[dict[str, Any]] = []
    created_riders: list[dict[str, Any]] = []

    customer_objs: list[Customer] = []
    for c in payload.customers:
        suffix = uuid4().hex[:8]
        obj = Customer(
            name=c.name,
            email=c.email or f"eval_cust_{suffix}@example.com",
            phone=c.phone or f"91{suffix[:8]}",
            password_hash=password_hash,
            address=c.address,
            latitude=Decimal(str(round(c.lat, 6))) if c.lat is not None else None,
            longitude=Decimal(str(round(c.lng, 6))) if c.lng is not None else None,
        )
        db.add(obj)
        customer_objs.append(obj)

    restaurant_objs: list[Restaurant] = []
    for r in payload.restaurants:
        suffix = uuid4().hex[:8]
        obj = Restaurant(
            name=r.name,
            email=r.email or f"eval_rest_{suffix}@example.com",
            phone=r.phone or f"92{suffix[:8]}",
            password_hash=password_hash,
            address=r.address,
            latitude=Decimal(str(round(r.lat, 6))) if r.lat is not None else None,
            longitude=Decimal(str(round(r.lng, 6))) if r.lng is not None else None,
        )
        db.add(obj)
        restaurant_objs.append(obj)

    rider_objs: list[Rider] = []
    for rd in payload.riders:
        suffix = uuid4().hex[:8]
        obj = Rider(
            name=rd.name,
            email=rd.email or f"eval_rider_{suffix}@example.com",
            phone=rd.phone or f"93{suffix[:8]}",
            password_hash=password_hash,
            vehicle_type=rd.vehicle_type,
            capacity=rd.capacity,
            active_orders_count=0,
            is_available=True,
            current_lat=Decimal(str(round(rd.lat, 6))) if rd.lat is not None else None,
            current_lng=Decimal(str(round(rd.lng, 6))) if rd.lng is not None else None,
        )
        db.add(obj)
        rider_objs.append(obj)

    await db.commit()

    for obj in customer_objs:
        await db.refresh(obj)
        created_customers.append(
            {
                "id": obj.id,
                "email": obj.email,
                "token": create_access_token({"sub": str(obj.id), "role": "customer"}),
            }
        )
    for obj in restaurant_objs:
        await db.refresh(obj)
        created_restaurants.append(
            {
                "id": obj.id,
                "email": obj.email,
                "token": create_access_token({"sub": str(obj.id), "role": "restaurant"}),
            }
        )
    for obj in rider_objs:
        await db.refresh(obj)
        created_riders.append(
            {
                "id": obj.id,
                "email": obj.email,
                "capacity": obj.capacity,
                "token": create_access_token({"sub": str(obj.id), "role": "rider"}),
            }
        )

    return {
        "customers": created_customers,
        "restaurants": created_restaurants,
        "riders": created_riders,
    }


# --- 3.M7 POST /api/support/ask ---


@router.post("/support/ask")
async def ask_support_api(
    payload: SupportAskRequest,
    db: AsyncSession = Depends(get_db),
):
    return await answer_support_question(db, payload.order_id, payload.question)
