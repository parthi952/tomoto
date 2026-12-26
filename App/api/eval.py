from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from passlib.context import CryptContext

from App.api.schemas import EvalActorsInput, EvalActorsOutput
from connectionDB import get_db, settings
from middleware.auth import create_access_token
from module.customer import Customer
from module.restaurant import Restaurant
from module.rider import Rider

router = APIRouter(prefix="/api/eval", tags=["Evaluation"])
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")


@router.post("/actors", response_model=EvalActorsOutput, status_code=201)
async def create_eval_actors(
    payload: EvalActorsInput,
    db: AsyncSession = Depends(get_db),
):
    if not settings.EVAL_MODE:
        raise HTTPException(status_code=404, detail="Not found")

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
