from fastapi import APIRouter, Depends, HTTPException, Query, Request, WebSocket, WebSocketDisconnect, status
import jwt
from pydantic import ValidationError
from redis.exceptions import RedisError
from sqlalchemy import func, select
from service.order_state import assign_rider_atomic, broadcast_order_event, normalize_order_status, validate_transition
from service.websoket import manager
from passlib.context import CryptContext
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from App.api.schemas import RiderLocationInput
from App.rider.schemas.schemas import (
    RiderCreate,
    RiderLocationUpdate,
    RiderLogin,
    RiderOrderStatusUpdate,
    TokenOut,
)
from connectionDB import get_db
from middleware.auth import auth_settings, create_access_token, require_rider
from module.restaurant import Order, Restaurant
from module.rider import Rider
from service.dispatch import update_rider_location

router = APIRouter(prefix="/rider", tags=["Rider"])
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")


@router.post("/register", status_code=status.HTTP_201_CREATED)
async def register_rider(payload: RiderCreate, db: AsyncSession = Depends(get_db)):
    existing = await db.scalar(
        select(Rider.id).where((Rider.email == payload.email) | (Rider.phone == payload.phone))
    )
    if existing:
        raise HTTPException(status_code=409, detail="Email or phone already registered")

    rider = Rider(
        name=payload.name,
        email=payload.email,
        phone=payload.phone,
        password_hash=pwd_context.hash(payload.password),
        profile_image_url=payload.profile_image_url,
        vehicle_type=payload.vehicle_type,
        capacity=payload.capacity,
    )
    db.add(rider)
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        if getattr(exc.orig, "sqlstate", None) == "23505":
            raise HTTPException(status_code=409, detail="Email or phone already registered") from exc
        raise
    await db.refresh(rider)
    return {
        "id": rider.id,
        "public_id": rider.public_id,
        "name": rider.name,
        "email": rider.email,
        "profile_image_url": rider.profile_image_url,
    }


@router.post("/login", response_model=TokenOut)
async def login_rider(payload: RiderLogin, db: AsyncSession = Depends(get_db)):
    rider = await db.scalar(select(Rider).where(Rider.email == payload.email))
    if not rider or not pwd_context.verify(payload.password, rider.password_hash):
        raise HTTPException(status_code=401, detail="Invalid credentials")

    token = create_access_token({"sub": str(rider.id), "role": "rider"})
    return TokenOut(access_token=token, public_id=rider.public_id)


@router.get("/me")
async def get_rider_profile(
    user: dict = Depends(require_rider),
    db: AsyncSession = Depends(get_db),
):
    rider = await db.get(Rider, int(user["sub"]))
    if not rider:
        raise HTTPException(status_code=404, detail="Rider not found")
    return {
        "id": rider.id,
        "name": rider.name,
        "email": rider.email,
        "phone": rider.phone,
        "vehicle_type": rider.vehicle_type,
        "is_available": rider.is_available,
    }


@router.patch("/me")
async def update_rider_profile(
    payload: dict,
    user: dict = Depends(require_rider),
    db: AsyncSession = Depends(get_db),
):
    rider = await db.get(Rider, int(user["sub"]))
    if not rider:
        raise HTTPException(status_code=404, detail="Rider not found")
    for field in ("name", "phone", "vehicle_type"):
        if field in payload and payload[field] is not None:
            setattr(rider, field, payload[field])
    await db.commit()
    await db.refresh(rider)
    return {
        "id": rider.id,
        "name": rider.name,
        "email": rider.email,
        "phone": rider.phone,
        "vehicle_type": rider.vehicle_type,
        "is_available": rider.is_available,
    }


@router.patch("/availability")
async def update_availability(
    payload: RiderLocationUpdate,
    request: Request,
    user: dict = Depends(require_rider),
    db: AsyncSession = Depends(get_db),
):
    rider = await db.get(Rider, int(user["sub"]))
    if not rider:
        raise HTTPException(status_code=404, detail="Rider not found")

    rider.is_available = payload.is_available
    rider.current_lat = payload.current_lat
    rider.current_lng = payload.current_lng
    if payload.current_lat is not None and payload.current_lng is not None:
        from datetime import datetime, timezone
        from service.dispatch import update_rider_location

        redis = getattr(request.app.state, "dispatch_redis", None)
        if redis is None:
            raise HTTPException(status_code=503, detail="Location service is unavailable")
        rider.last_location_at = datetime.now(timezone.utc)
    await db.commit()
    if payload.current_lat is not None and payload.current_lng is not None:
        try:
            await update_rider_location(
                redis,
                rider.id,
                float(payload.current_lat),
                float(payload.current_lng),
            )
        except RedisError as exc:
            raise HTTPException(status_code=503, detail="Location service is unavailable") from exc
    return {"is_available": rider.is_available}


@router.get("/orders")
async def list_assigned_orders(
    order_status: str = Query("READY"),
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
    user: dict = Depends(require_rider),
    db: AsyncSession = Depends(get_db),
):
    # Uses idx_orders_rider_status
    stmt = (
        select(
            Order.id,
            Order.public_id,
            Order.restaurant_id,
            Restaurant.public_id.label("restaurant_public_id"),
            Order.delivery_address,
            Order.status,
            Order.total_amount,
        )
        .join(Restaurant, Restaurant.id == Order.restaurant_id)
        .where(
            Order.rider_id == int(user["sub"]),
            Order.status == normalize_order_status(order_status),
        )
        .limit(limit)
        .offset(offset)
    )
    return list((await db.execute(stmt)).mappings().all())


@router.get("/orders/available")
async def list_available_orders(
    _user: dict = Depends(require_rider),
    db: AsyncSession = Depends(get_db),
):
    stmt = (
        select(
            Order.id,
            Order.public_id,
            Order.status,
            Order.total_amount,
            Order.delivery_address,
            Order.created_at,
            Restaurant.name.label("restaurant_name"),
        )
        .join(Restaurant, Restaurant.id == Order.restaurant_id)
        .where(Order.status == "READY", Order.rider_id.is_(None))
        .order_by(Order.created_at.desc())
        .limit(20)
    )
    return list((await db.execute(stmt)).mappings().all())


@router.post("/orders/{order_id}/accept")
async def accept_available_order(
    order_id: int,
    user: dict = Depends(require_rider),
    db: AsyncSession = Depends(get_db),
):
    order, rider = await assign_rider_atomic(db, order_id, int(user["sub"]))
    return {
        "message": "Order accepted",
        "order_id": order.id,
        "status": order.status,
        "rider_id": rider.id,
    }


@router.patch("/orders/{order_id}/status")
async def update_rider_order_status(
    order_id: int,
    payload: RiderOrderStatusUpdate,
    request: Request,
    user: dict = Depends(require_rider),
    db: AsyncSession = Depends(get_db),
):
    order = await db.get(Order, order_id, with_for_update=True)
    if order is None:
        raise HTTPException(status_code=404, detail="Order not found")
    if order.rider_id != int(user["sub"]):
        raise HTTPException(status_code=403, detail="Order is not assigned to this rider")

    target_status = normalize_order_status(payload.status)
    current_status = normalize_order_status(order.status)
    if target_status != current_status:
        validate_transition(current_status, target_status, "rider")
        order.status = target_status
        if target_status == "DELIVERED":
            active_orders = await db.scalar(
                select(func.count(Order.id)).where(
                    Order.rider_id == order.rider_id,
                    Order.id != order.id,
                    Order.status.in_(("READY", "PICKED_UP")),
                )
            )
            rider = await db.get(Rider, order.rider_id)
            if rider:
                rider.is_available = (active_orders or 0) < rider.capacity
        await db.commit()
        await db.refresh(order)
    if target_status == "DELIVERED":
        redis = getattr(request.app.state, "dispatch_redis", None)
        if redis is None:
            raise HTTPException(status_code=503, detail="Dispatch queue is unavailable")
        try:
            from service.dispatch import enqueue_waiting_orders

            await enqueue_waiting_orders(redis, db)
        except RedisError as exc:
            raise HTTPException(status_code=503, detail="Dispatch queue is unavailable") from exc
    await broadcast_order_event(order, event="order.status_updated", db=db)
    return {"order_id": order.id, "status": normalize_order_status(order.status)}


@router.websocket("/ws/riders/{rider_id}")
async def rider_location_ws(
    websocket: WebSocket,
    rider_id: int,
    db: AsyncSession = Depends(get_db),
):
    token = websocket.query_params.get("token")
    if not token:
        await websocket.close(code=4401)
        return
    try:
        user = jwt.decode(
            token,
            auth_settings.JWT_SECRET,
            algorithms=[auth_settings.JWT_ALGORITHM],
        )
        actor_id = int(user["sub"])
        role = user["role"]
    except (jwt.InvalidTokenError, KeyError, TypeError, ValueError):
        await websocket.close(code=4401)
        return
    if role not in {"rider", "admin"} or (role == "rider" and actor_id != rider_id):
        await websocket.close(code=4403)
        return
    rider = await db.get(Rider, rider_id)
    if rider is None:
        await websocket.close(code=4404)
        return
    redis = getattr(websocket.app.state, "dispatch_redis", None)
    if redis is None:
        await websocket.close(code=1013)
        return

    room = f"rider:{rider_id}"
    await manager.connect(room, websocket)
    try:
        while True:
            data = await websocket.receive_json()
            try:
                location = RiderLocationInput.model_validate(data)
            except ValidationError:
                await websocket.send_json(
                    {"error": {"code": "VALIDATION_ERROR", "message": "Invalid location payload"}}
                )
                continue

            from datetime import datetime, timezone

            rider.current_lat = location.latitude
            rider.current_lng = location.longitude
            rider.last_location_at = datetime.now(timezone.utc)
            await db.commit()
            try:
                await update_rider_location(
                    redis,
                    rider.id,
                    float(location.latitude),
                    float(location.longitude),
                )
            except RedisError:
                await websocket.send_json(
                    {"error": {"code": "LOCATION_UNAVAILABLE", "message": "Location service unavailable"}}
                )
                continue

            assigned_orders = (
                await db.execute(
                    select(Order).where(
                        Order.rider_id == rider.id,
                        Order.status.in_(("READY", "PICKED_UP")),
                    )
                )
            ).scalars().all()
            for order in assigned_orders:
                await broadcast_order_event(order, event="rider.location_updated", db=db)
            await manager.broadcast(
                room,
                {
                    "event": "rider.location_updated",
                    "rider_id": rider.id,
                    "latitude": float(location.latitude),
                    "longitude": float(location.longitude),
                },
            )
    except (WebSocketDisconnect, RuntimeError):
        manager.disconnect(room, websocket)

