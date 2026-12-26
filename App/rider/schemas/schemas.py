from decimal import Decimal
from uuid import UUID
from pydantic import BaseModel, EmailStr, Field


class RiderCreate(BaseModel):
    name: str = Field(min_length=2, max_length=100)
    email: EmailStr
    phone: str = Field(min_length=7, max_length=20)
    password: str = Field(min_length=6)
    profile_image_url: str | None = Field(default=None, max_length=2048)
    vehicle_type: str = Field(min_length=2, max_length=40)
    capacity: int = Field(default=1, ge=1, le=100)


class RiderLogin(BaseModel):
    email: EmailStr
    password: str


class RiderLocationUpdate(BaseModel):
    is_available: bool
    current_lat: Decimal | None = None
    current_lng: Decimal | None = None


class RiderOrderStatusUpdate(BaseModel):
    status: str = Field(pattern="^(PICKED_UP|DELIVERED|picked_up|delivered)$")


class TokenOut(BaseModel):
    access_token: str
    public_id: UUID
    token_type: str = "bearer"
