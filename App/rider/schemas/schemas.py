from decimal import Decimal
from pydantic import BaseModel, EmailStr, Field


class RiderCreate(BaseModel):
    name: str = Field(min_length=2, max_length=100)
    email: EmailStr
    phone: str = Field(min_length=7, max_length=20)
    password: str = Field(min_length=6)
    vehicle_type: str = Field(min_length=2, max_length=40)


class RiderLogin(BaseModel):
    email: EmailStr
    password: str


class RiderLocationUpdate(BaseModel):
    is_available: bool
    current_lat: Decimal | None = None
    current_lng: Decimal | None = None


class RiderOrderStatusUpdate(BaseModel):
    status: str = Field(pattern="^(picked_up|delivered)$")


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"
