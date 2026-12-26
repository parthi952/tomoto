from decimal import Decimal
from uuid import UUID
from pydantic import BaseModel, EmailStr, Field, model_validator


class CustomerCreate(BaseModel):
    name: str = Field(min_length=2, max_length=100)
    email: EmailStr
    phone: str = Field(min_length=7, max_length=20)
    password: str = Field(min_length=6)
    profile_image_url: str | None = Field(default=None, max_length=2048)
    address: str | None = None
    latitude: Decimal | None = Field(default=None, ge=-90, le=90)
    longitude: Decimal | None = Field(default=None, ge=-180, le=180)

    @model_validator(mode="after")
    def require_coordinate_pair(self):
        if (self.latitude is None) != (self.longitude is None):
            raise ValueError("latitude and longitude must be provided together")
        return self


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
    delivery_latitude: Decimal | None = Field(default=None, ge=-90, le=90)
    delivery_longitude: Decimal | None = Field(default=None, ge=-180, le=180)
    items: list[OrderItemIn] = Field(min_length=1)

    @model_validator(mode="after")
    def require_coordinate_pair(self):
        if (self.delivery_latitude is None) != (self.delivery_longitude is None):
            raise ValueError("delivery latitude and longitude must be provided together")
        return self


class TokenOut(BaseModel):
    access_token: str
    public_id: UUID
    token_type: str = "bearer"
