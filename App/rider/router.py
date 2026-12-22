from fastapi import APIRouter, Depends, HTTPException, Query, status
from passlib.context import CryptContext
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from App.rider.schemas.schemas import (
    RiderCreate,
    RiderLocationUpdate,
    RiderLogin,
    RiderOrderStatusUpdate,
    TokenOut,
)
from connectionDB import get_db
from middleware.auth import create_access_token, require_rider
from module.restaurant import Order, Restaurant
from module.rider import Rider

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
    user: dict = Depends(require_rider),
    db: AsyncSession = Depends(get_db),
):
    rider = await db.get(Rider, int(user["sub"]))
    if not rider:
        raise HTTPException(status_code=404, detail="Rider not found")

    rider.is_available = payload.is_available
    rider.current_lat = payload.current_lat
    rider.current_lng = payload.current_lng
    await db.commit()
    return {"is_available": rider.is_available}


@router.get("/orders")
async def list_assigned_orders(
    order_status: str = Query("preparing"),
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
        .where(Order.rider_id == int(user["sub"]), Order.status == order_status)
        .limit(limit)
        .offset(offset)
    )
    return list((await db.execute(stmt)).mappings().all())


@router.patch("/orders/{order_id}/status")
async def update_delivery_status(
    order_id: int,
    payload: RiderOrderStatusUpdate,
    user: dict = Depends(require_rider),
    db: AsyncSession = Depends(get_db),
):
    order = await db.get(Order, order_id)
    if not order or order.rider_id != int(user["sub"]):
        raise HTTPException(status_code=404, detail="Order not found")

    order.status = payload.status
    await db.commit()
    return {"order_id": order.id, "order_public_id": order.public_id, "status": order.status}
