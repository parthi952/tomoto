from decimal import Decimal
from uuid import UUID
from pydantic import BaseModel, EmailStr, Field


class CustomerCreate(BaseModel):
    name: str = Field(min_length=2, max_length=100)
    email: EmailStr
    phone: str = Field(min_length=7, max_length=20)
    password: str = Field(min_length=6)
    profile_image_url: str | None = Field(default=None, max_length=2048)
    address: str | None = None


class CustomerLogin(BaseModel):
    email: EmailStr
    password: str


class CustomerOut(BaseModel):
    id: int
    public_id: UUID
    name: str
    email: EmailStr
    phone: str
    profile_image_url: str | None
    address: str | None
    is_active: bool

    model_config = {"from_attributes": True}


class OrderItemIn(BaseModel):
    menu_item_id: int
    quantity: int = Field(gt=0)


class OrderCreate(BaseModel):
    restaurant_id: int
    delivery_address: str = Field(min_length=5)
    items: list[OrderItemIn] = Field(min_length=1)


class TokenOut(BaseModel):
    access_token: str
    public_id: UUID
    token_type: str = "bearer"
