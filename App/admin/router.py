from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from passlib.context import CryptContext
from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from App.admin.schemas.schemas import AdminCreate, AdminLogin, AdminOut, TokenOut
from connectionDB import get_db
from middleware.auth import create_access_token, require_admin
from module.admin import Admin
from module.restaurant import Restaurant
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
    request: Request,
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
    _: dict = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    redis = getattr(request.app.state, "dispatch_redis", None)
    if redis is None:
        raise HTTPException(status_code=503, detail="Location service is unavailable")
    try:
        active_ids = await online_rider_ids(redis)
    except RedisError as exc:
        raise HTTPException(status_code=503, detail="Location service is unavailable") from exc
    if not active_ids:
        return []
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
        .where(Rider.is_available.is_(True), Rider.id.in_(active_ids))
        .limit(limit)
        .offset(offset)
    )
    return list((await db.execute(stmt)).mappings().all())


from service.order_state import assign_rider_atomic
from service.dispatch import online_rider_ids


@router.patch("/orders/{order_id}/assign-rider/{rider_id}")
async def assign_rider(
    order_id: int,
    rider_id: int,
    _: dict = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    order, rider = await assign_rider_atomic(db, order_id, rider_id)
    return {
        "message": "Rider assigned",
        "order_id": order.id,
        "order_public_id": order.public_id,
        "status": order.status,
        "rider_id": rider.id,
        "rider_public_id": rider.public_id,
    }
