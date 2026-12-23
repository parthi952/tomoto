from decimal import Decimal
from uuid import UUID
from pydantic import BaseModel, EmailStr, Field


class RestaurantCreate(BaseModel):
    name: str = Field(min_length=2, max_length=150)
    email: EmailStr
    phone: str = Field(min_length=7, max_length=20)
    password: str = Field(min_length=6)
    cuisine_type: str | None = None
    logo_url: str | None = Field(default=None, max_length=2048)
    address: str = Field(min_length=5)


class RestaurantLogin(BaseModel):
    email: EmailStr
    password: str


class MenuItemCreate(BaseModel):
    name: str = Field(min_length=2, max_length=150)
    description: str | None = None
    image_url: str | None = Field(default=None, max_length=2048)
    price: Decimal = Field(ge=0)
    category: str | None = None
    image_url: str | None = None


class OrderStatusUpdate(BaseModel):
    status: str = Field(pattern="^(confirmed|preparing|ready|cancelled)$")


class TokenOut(BaseModel):
    access_token: str
    public_id: UUID
    token_type: str = "bearer"
