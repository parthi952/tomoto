from fastapi import APIRouter, Depends, HTTPException, Query, status
from passlib.context import CryptContext
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from App.admin.schemas.schemas import AdminCreate, AdminLogin, AdminOut, TokenOut
from connectionDB import get_db
from middleware.auth import create_access_token, require_admin
from module.admin import Admin
from module.restaurant import Order, Restaurant
from module.rider import Rider

router = APIRouter(prefix="/admin", tags=["Admin"])
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")


@router.post("/register", response_model=AdminOut, status_code=status.HTTP_201_CREATED)
async def register_admin(
    payload: AdminCreate,
    _: dict = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    existing = await db.scalar(select(Admin.id).where(Admin.email == payload.email))
    if existing:
        raise HTTPException(status_code=409, detail="Email already registered")

    admin = Admin(
        name=payload.name,
        email=payload.email,
        password_hash=pwd_context.hash(payload.password),
        role="admin",
    )
    db.add(admin)
    await db.commit()
    await db.refresh(admin)
    return admin


@router.post("/login", response_model=TokenOut)
async def login_admin(payload: AdminLogin, db: AsyncSession = Depends(get_db)):
    admin = await db.scalar(select(Admin).where(Admin.email == payload.email))
    if not admin or not pwd_context.verify(payload.password, admin.password_hash):
        raise HTTPException(status_code=401, detail="Invalid credentials")
    if not admin.is_active:
        raise HTTPException(status_code=403, detail="Account disabled")

    token = create_access_token({"sub": str(admin.id), "role": "admin"})
    return TokenOut(access_token=token)


@router.get("/me", response_model=AdminOut)
async def get_admin_profile(
    user: dict = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    admin = await db.get(Admin, int(user["sub"]))
    if not admin:
        raise HTTPException(status_code=404, detail="Admin not found")
    return admin


@router.patch("/me", response_model=AdminOut)
async def update_admin_profile(
    payload: dict,
    user: dict = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    admin = await db.get(Admin, int(user["sub"]))
    if not admin:
        raise HTTPException(status_code=404, detail="Admin not found")
    if "name" in payload and payload["name"]:
        admin.name = payload["name"]
    await db.commit()
    await db.refresh(admin)
    return admin


@router.get("/restaurants")
async def list_restaurants(
    is_open: bool | None = None,
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
    _: dict = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    stmt = select(
        Restaurant.id,
        Restaurant.public_id,
        Restaurant.name,
        Restaurant.cuisine_type,
        Restaurant.is_open,
        Restaurant.rating,
    )
    if is_open is not None:
        stmt = stmt.where(Restaurant.is_open == is_open)
    stmt = stmt.order_by(Restaurant.rating.desc()).limit(limit).offset(offset)
    rows = (await db.execute(stmt)).mappings().all()
    return list(rows)


@router.get("/riders/available")
async def list_available_riders(
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
    _: dict = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    # Uses partial index idx_riders_available
    stmt = (
        select(
            Rider.id,
            Rider.public_id,
            Rider.name,
            Rider.phone,
            Rider.vehicle_type,
            Rider.current_lat,
            Rider.current_lng,
        )
        .where(Rider.is_available.is_(True))
        .limit(limit)
        .offset(offset)
    )
    return list((await db.execute(stmt)).mappings().all())


@router.patch("/orders/{order_id}/assign-rider/{rider_id}")
async def assign_rider(
    order_id: int,
    rider_id: int,
    _: dict = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    order = await db.get(Order, order_id)
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    rider = await db.get(Rider, rider_id)
    if not rider or not rider.is_available:
        raise HTTPException(status_code=400, detail="Rider not available")

    order.rider_id = rider_id
    await db.commit()
    return {
        "message": "Rider assigned",
        "order_id": order_id,
        "order_public_id": order.public_id,
        "rider_id": rider_id,
        "rider_public_id": rider.public_id,
    }
