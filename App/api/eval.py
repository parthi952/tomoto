from decimal import Decimal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException
from passlib.context import CryptContext
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from App.api.schemas import EvalActorsInput
from connectionDB import get_db, settings
from middleware.auth import create_access_token
from module.customer import Customer
from module.restaurant import Restaurant
from module.rider import Rider

router = APIRouter(prefix="/api/eval", tags=["Evaluation"])
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")


class EvalNear(BaseModel):
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)


class EvalBulkActorsInput(BaseModel):
    riders: int = Field(default=0, ge=0, le=200)
    restaurants: int = Field(default=0, ge=0, le=200)
    customers: int = Field(default=0, ge=0, le=200)
    near: EvalNear | None = None
    rider_capacity: int = Field(default=2, ge=1, le=100)


@router.post("/actors", status_code=201)
async def create_eval_actors(
    payload: EvalBulkActorsInput | EvalActorsInput,
    db: AsyncSession = Depends(get_db),
):
    if not settings.EVAL_MODE:
        raise HTTPException(status_code=404, detail="Not found")

    if isinstance(payload, EvalActorsInput):
        entities = []
        for actor in payload.actors:
            password_hash = pwd_context.hash(actor.password)
            if actor.role == "customer":
                entity = Customer(
                    name=actor.name,
                    email=actor.email,
                    phone=actor.phone,
                    password_hash=password_hash,
                    address=actor.address,
                    latitude=actor.latitude,
                    longitude=actor.longitude,
                )
            elif actor.role == "restaurant":
                entity = Restaurant(
                    name=actor.name,
                    email=actor.email,
                    phone=actor.phone,
                    password_hash=password_hash,
                    cuisine_type=actor.cuisine_type,
                    address=actor.address or "Evaluation Restaurant",
                    latitude=actor.latitude,
                    longitude=actor.longitude,
                )
            else:
                entity = Rider(
                    name=actor.name,
                    email=actor.email,
                    phone=actor.phone,
                    password_hash=password_hash,
                    vehicle_type=actor.vehicle_type or "Bike",
                    capacity=actor.capacity or 1,
                )
            db.add(entity)
            entities.append((actor.role, entity))

        try:
            await db.flush()
            response = [
                {
                    "role": role,
                    "id": entity.id,
                    "public_id": str(entity.public_id),
                    "token": create_access_token({"sub": str(entity.id), "role": role}),
                    "capacity": entity.capacity if role == "rider" else None,
                }
                for role, entity in entities
            ]
            await db.commit()
        except IntegrityError as exc:
            await db.rollback()
            raise HTTPException(
                status_code=409,
                detail="One or more actor email addresses or phone numbers are already registered",
            ) from exc
        return {"actors": response}

    # Exact automated evaluation contract:
    # {"riders": n, "restaurants": n, "customers": n, "near": {"lat", "lng"}, "rider_capacity": 2}
    # -> {"riders": [{"id", "token", "capacity"}], "restaurants": [{"id", "token"}], "customers": [{"id", "token"}]}
    lat = Decimal(f"{payload.near.lat:.6f}") if payload.near else Decimal("13.082700")
    lng = Decimal(f"{payload.near.lng:.6f}") if payload.near else Decimal("80.270700")
    password_hash = pwd_context.hash("eval-password-123")
    suffix = uuid4().hex[:8]

    rider_entities: list[Rider] = []
    for i in range(payload.riders):
        rider = Rider(
            name=f"Eval Rider {i + 1}",
            email=f"eval_rider_{suffix}_{i}@example.com",
            phone=f"91{suffix[:4]}{i:04d}",
            password_hash=password_hash,
            vehicle_type="Bike",
            capacity=payload.rider_capacity,
            is_available=True,
            current_lat=lat,
            current_lng=lng,
        )
        db.add(rider)
        rider_entities.append(rider)

    restaurant_entities: list[Restaurant] = []
    for i in range(payload.restaurants):
        rest = Restaurant(
            name=f"Eval Restaurant {i + 1}",
            email=f"eval_rest_{suffix}_{i}@example.com",
            phone=f"92{suffix[:4]}{i:04d}",
            password_hash=password_hash,
            cuisine_type="General",
            address="Evaluation Restaurant",
            latitude=lat,
            longitude=lng,
            is_open=True,
        )
        db.add(rest)
        restaurant_entities.append(rest)

    customer_entities: list[Customer] = []
    for i in range(payload.customers):
        cust = Customer(
            name=f"Eval Customer {i + 1}",
            email=f"eval_cust_{suffix}_{i}@example.com",
            phone=f"93{suffix[:4]}{i:04d}",
            password_hash=password_hash,
            address="Evaluation Customer Address",
            latitude=lat,
            longitude=lng,
            is_active=True,
        )
        db.add(cust)
        customer_entities.append(cust)

    try:
        await db.flush()
        result = {
            "riders": [
                {
                    "id": r.id,
                    "token": create_access_token({"sub": str(r.id), "role": "rider"}),
                    "capacity": r.capacity,
                }
                for r in rider_entities
            ],
            "restaurants": [
                {
                    "id": rest.id,
                    "token": create_access_token({"sub": str(rest.id), "role": "restaurant"}),
                }
                for rest in restaurant_entities
            ],
            "customers": [
                {
                    "id": c.id,
                    "token": create_access_token({"sub": str(c.id), "role": "customer"}),
                }
                for c in customer_entities
            ],
        }
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(
            status_code=409,
            detail="One or more actor email addresses or phone numbers are already registered",
        ) from exc
    return result
