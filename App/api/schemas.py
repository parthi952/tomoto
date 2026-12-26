from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, EmailStr, Field, model_validator


class OrderItemInput(BaseModel):
    menu_item_id: int = Field(gt=0)
    quantity: int = Field(gt=0, le=100)


class ApiOrderCreate(BaseModel):
    restaurant_id: int = Field(gt=0)
    delivery_address: str = Field(min_length=5, max_length=2048)
    delivery_latitude: Decimal | None = Field(default=None, ge=-90, le=90)
    delivery_longitude: Decimal | None = Field(default=None, ge=-180, le=180)
    items: list[OrderItemInput] = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def require_coordinate_pair(self):
        if (self.delivery_latitude is None) != (self.delivery_longitude is None):
            raise ValueError("delivery latitude and longitude must be provided together")
        return self


class ApiOrderOut(BaseModel):
    id: int
    status: str
    total: str


class OrderStatusInput(BaseModel):
    status: str = Field(min_length=1, max_length=30)


class EvalActorInput(BaseModel):
    role: Literal["customer", "restaurant", "rider"]
    name: str = Field(min_length=2, max_length=150)
    email: EmailStr
    phone: str = Field(min_length=7, max_length=20)
    password: str = Field(min_length=8, max_length=128)
    vehicle_type: str | None = Field(default=None, min_length=2, max_length=40)
    capacity: int | None = Field(default=None, ge=1, le=100)
    address: str | None = Field(default=None, min_length=5, max_length=2048)
    cuisine_type: str | None = Field(default=None, max_length=80)
    latitude: Decimal | None = Field(default=None, ge=-90, le=90)
    longitude: Decimal | None = Field(default=None, ge=-180, le=180)

    @model_validator(mode="after")
    def require_coordinate_pair(self):
        if (self.latitude is None) != (self.longitude is None):
            raise ValueError("latitude and longitude must be provided together")
        return self


class EvalActorsInput(BaseModel):
    actors: list[EvalActorInput] = Field(min_length=1, max_length=100)


class EvalActorOutput(BaseModel):
    role: str
    id: int
    public_id: str
    token: str
    capacity: int | None = None


class EvalActorsOutput(BaseModel):
    actors: list[EvalActorOutput]


class OfferOutput(BaseModel):
    offer_id: str
    order_id: int
    expires_at: str


class RiderLocationInput(BaseModel):
    latitude: Decimal = Field(ge=-90, le=90)
    longitude: Decimal = Field(ge=-180, le=180)


class PaymentWebhookEvent(BaseModel):
    event_id: str = Field(min_length=1, max_length=255)
    type: str = Field(min_length=1, max_length=100)
    order_id: str = Field(min_length=1, max_length=64)
    data: dict[str, Any] = Field(default_factory=dict)


class SupportAskInput(BaseModel):
    question: str = Field(min_length=3, max_length=2000)
    order_id: str | None = Field(default=None, max_length=64)


class SupportAskOutput(BaseModel):
    answer: str
    tools_used: list[str]
