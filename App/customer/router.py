from decimal import Decimal
from fastapi import APIRouter, Depends, HTTPException, Query, status
from service.order_state import broadcast_order_event
from passlib.context import CryptContext
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from App.customer.schemas.schemas import (
    CustomerCreate,
    CustomerLogin,
    CustomerOut,
    OrderCreate,
    TokenOut,
)
from connectionDB import get_db
from middleware.auth import create_access_token, require_customer
from module.customer import Customer
from module.restaurant import MenuItem, Order, OrderItem, Restaurant

router = APIRouter(prefix="/customer", tags=["Customer"])
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")


@router.post("/register", response_model=CustomerOut, status_code=status.HTTP_201_CREATED)
async def register_customer(payload: CustomerCreate, db: AsyncSession = Depends(get_db)):
    existing = await db.scalar(
        select(Customer.id).where((Customer.email == payload.email) | (Customer.phone == payload.phone))
    )
    if existing:
        raise HTTPException(status_code=409, detail="Email or phone already registered")

    customer = Customer(
        name=payload.name,
        email=payload.email,
        phone=payload.phone,
        password_hash=pwd_context.hash(payload.password),
        profile_image_url=payload.profile_image_url,
        address=payload.address,
    )
    db.add(customer)
    await db.commit()
    await db.refresh(customer)
    return customer


@router.post("/login", response_model=TokenOut)
async def login_customer(payload: CustomerLogin, db: AsyncSession = Depends(get_db)):
    customer = await db.scalar(select(Customer).where(Customer.email == payload.email))
    if not customer or not pwd_context.verify(payload.password, customer.password_hash):
        raise HTTPException(status_code=401, detail="Invalid credentials")
    if not customer.is_active:
        raise HTTPException(status_code=403, detail="Account disabled")

    token = create_access_token({"sub": str(customer.id), "role": "customer"})
    return TokenOut(access_token=token, public_id=customer.public_id)


@router.get("/me", response_model=CustomerOut)
async def get_customer_profile(
    user: dict = Depends(require_customer),
    db: AsyncSession = Depends(get_db),
):
    customer = await db.get(Customer, int(user["sub"]))
    if not customer:
        raise HTTPException(status_code=404, detail="Customer not found")
    return customer


@router.patch("/me", response_model=CustomerOut)
async def update_customer_profile(
    payload: dict,
    user: dict = Depends(require_customer),
    db: AsyncSession = Depends(get_db),
):
    customer = await db.get(Customer, int(user["sub"]))
    if not customer:
        raise HTTPException(status_code=404, detail="Customer not found")
    for field in ("name", "phone", "address"):
        if field in payload and payload[field] is not None:
            setattr(customer, field, payload[field])
    await db.commit()
    await db.refresh(customer)
    return customer


@router.get("/restaurants")
async def browse_restaurants(
    cuisine_type: str | None = None,
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_db),
):
    # Uses idx_restaurants_open_cuisine & idx_restaurants_rating
    stmt = select(
        Restaurant.id,
        Restaurant.public_id,
        Restaurant.name,
        Restaurant.logo_url,
        Restaurant.cuisine_type,
        Restaurant.address,
        Restaurant.rating,
    ).where(Restaurant.is_open.is_(True))
    if cuisine_type:
        stmt = stmt.where(Restaurant.cuisine_type == cuisine_type)
    stmt = stmt.order_by(Restaurant.rating.desc()).limit(limit).offset(offset)
    return list((await db.execute(stmt)).mappings().all())


@router.get("/restaurants/{restaurant_id}/menu")
async def get_restaurant_menu(restaurant_id: int, db: AsyncSession = Depends(get_db)):
    # Uses idx_menu_items_restaurant_avail
    stmt = select(
        MenuItem.id,
        MenuItem.public_id,
        MenuItem.name,
        MenuItem.description,
        MenuItem.image_url,
        MenuItem.price,
        MenuItem.category,
        MenuItem.image_url,
    ).where(MenuItem.restaurant_id == restaurant_id, MenuItem.is_available.is_(True))
    return list((await db.execute(stmt)).mappings().all())


@router.post("/orders", status_code=status.HTTP_201_CREATED)
async def place_order(
    payload: OrderCreate,
    user: dict = Depends(require_customer),
    db: AsyncSession = Depends(get_db),
):
    customer_id = int(user["sub"])
    item_ids = [i.menu_item_id for i in payload.items]

    # Single batch query instead of N+1 queries
    rows = (
        await db.execute(
            select(MenuItem).where(
                MenuItem.id.in_(item_ids),
                MenuItem.restaurant_id == payload.restaurant_id,
                MenuItem.is_available.is_(True),
            )
        )
    ).scalars().all()
    menu_map = {m.id: m for m in rows}

    if len(menu_map) != len(set(item_ids)):
        raise HTTPException(status_code=400, detail="One or more menu items are unavailable")

    total = Decimal("0.00")
    order_items: list[OrderItem] = []
    for item in payload.items:
        menu_item = menu_map[item.menu_item_id]
        total += menu_item.price * item.quantity
        order_items.append(
            OrderItem(
                menu_item_id=menu_item.id,
                quantity=item.quantity,
                unit_price=menu_item.price,
            )
        )

    order = Order(
        customer_id=customer_id,
        restaurant_id=payload.restaurant_id,
        total_amount=total,
        delivery_address=payload.delivery_address,
    )
    db.add(order)
    await db.flush()

    for oi in order_items:
        oi.order_id = order.id
        db.add(oi)

    await db.commit()
    await db.refresh(order)
    await broadcast_order_event(order, event="order.created")
    return {
        "order_id": order.id,
        "order_public_id": order.public_id,
        "status": order.status,
        "total_amount": str(order.total_amount),
    }


@router.get("/orders")
async def my_orders(
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
    user: dict = Depends(require_customer),
    db: AsyncSession = Depends(get_db),
):
    # Uses idx_orders_customer_created
    stmt = (
        select(
            Order.id,
            Order.public_id,
            Order.restaurant_id,
            Restaurant.public_id.label("restaurant_public_id"),
            Order.status,
            Order.total_amount,
            Order.created_at,
        )
        .join(Restaurant, Restaurant.id == Order.restaurant_id)
        .where(Order.customer_id == int(user["sub"]))
        .order_by(Order.created_at.desc())
        .limit(limit)
        .offset(offset)
    )
    return list((await db.execute(stmt)).mappings().all())
