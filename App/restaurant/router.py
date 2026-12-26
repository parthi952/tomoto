from fastapi import APIRouter, Depends, HTTPException, Query, Request, WebSocket, WebSocketDisconnect, status
from service.order_state import broadcast_order_event, validate_transition
from service.websoket import manager
from passlib.context import CryptContext
from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from App.restaurant.schemas.schemas import (
    MenuItemCreate,
    OrderStatusUpdate,
    RestaurantCreate,
    RestaurantLogin,
    TokenOut,
)
from connectionDB import get_db
from middleware.auth import create_access_token, require_restaurant
from module.customer import Customer
from module.restaurant import MenuItem, Order, Restaurant
from service.dispatch import enqueue_order_ready

router = APIRouter(prefix="/restaurant", tags=["Restaurant"])
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")


@router.post("/register", status_code=status.HTTP_201_CREATED)
async def register_restaurant(payload: RestaurantCreate, db: AsyncSession = Depends(get_db)):
    existing = await db.scalar(select(Restaurant.id).where(Restaurant.email == payload.email))
    if existing:
        raise HTTPException(status_code=409, detail="Email already registered")

    restaurant = Restaurant(
        name=payload.name,
        email=payload.email,
        phone=payload.phone,
        password_hash=pwd_context.hash(payload.password),
        cuisine_type=payload.cuisine_type,
        logo_url=payload.logo_url,
        address=payload.address,
    )
    db.add(restaurant)
    await db.commit()
    await db.refresh(restaurant)
    return {
        "id": restaurant.id,
        "public_id": restaurant.public_id,
        "name": restaurant.name,
        "email": restaurant.email,
        "logo_url": restaurant.logo_url,
    }


@router.post("/login", response_model=TokenOut)
async def login_restaurant(payload: RestaurantLogin, db: AsyncSession = Depends(get_db)):
    restaurant = await db.scalar(select(Restaurant).where(Restaurant.email == payload.email))
    if not restaurant or not pwd_context.verify(payload.password, restaurant.password_hash):
        raise HTTPException(status_code=401, detail="Invalid credentials")

    token = create_access_token({"sub": str(restaurant.id), "role": "restaurant"})
    return TokenOut(access_token=token, public_id=restaurant.public_id)


@router.get("/me")
async def get_restaurant_profile(
    user: dict = Depends(require_restaurant),
    db: AsyncSession = Depends(get_db),
):
    restaurant = await db.get(Restaurant, int(user["sub"]))
    if not restaurant:
        raise HTTPException(status_code=404, detail="Restaurant not found")
    return {
        "id": restaurant.id,
        "name": restaurant.name,
        "email": restaurant.email,
        "phone": restaurant.phone,
        "cuisine_type": restaurant.cuisine_type,
        "address": restaurant.address,
        "is_open": restaurant.is_open,
    }


@router.patch("/me")
async def update_restaurant_profile(
    payload: dict,
    user: dict = Depends(require_restaurant),
    db: AsyncSession = Depends(get_db),
):
    restaurant = await db.get(Restaurant, int(user["sub"]))
    if not restaurant:
        raise HTTPException(status_code=404, detail="Restaurant not found")
    for field in ("name", "phone", "address", "cuisine_type"):
        if field in payload and payload[field] is not None:
            setattr(restaurant, field, payload[field])
    await db.commit()
    await db.refresh(restaurant)
    return {
        "id": restaurant.id,
        "name": restaurant.name,
        "email": restaurant.email,
        "phone": restaurant.phone,
        "cuisine_type": restaurant.cuisine_type,
        "address": restaurant.address,
        "is_open": restaurant.is_open,
    }


@router.get("/menu")
async def list_my_menu(
    user: dict = Depends(require_restaurant),
    db: AsyncSession = Depends(get_db),
):
    # Uses idx_menu_items_restaurant_avail
    stmt = (
        select(
            MenuItem.id,
            MenuItem.name,
            MenuItem.description,
            MenuItem.price,
            MenuItem.category,
            MenuItem.image_url,
            MenuItem.is_available,
        )
        .where(MenuItem.restaurant_id == int(user["sub"]))
        .order_by(MenuItem.category, MenuItem.id.desc())
    )
    return list((await db.execute(stmt)).mappings().all())


@router.patch("/orders/{order_id}/status")
async def update_order_status(
    order_id: int,
    payload: OrderStatusUpdate,
    request: Request,
    user: dict = Depends(require_restaurant),
    db: AsyncSession = Depends(get_db),
):
    order = await db.get(Order, order_id)
    if not order or order.restaurant_id != int(user["sub"]):
        raise HTTPException(status_code=404, detail="Order not found")

    validate_transition(order.status, payload.status, role="restaurant")
    order.status = payload.status
    await db.commit()

    if payload.status in {"ready", "READY"}:
        redis_client = getattr(request.app.state, "dispatch_redis", None)
        if redis_client is None:
            raise HTTPException(status_code=503, detail="Dispatch queue unavailable")
        try:
            await enqueue_order_ready(redis_client, order.id)
        except RedisError as exc:
            raise HTTPException(status_code=503, detail="Failed to enqueue dispatch job") from exc

    await broadcast_order_event(order, event="order.status_updated")
    return {
        "order_id": order.id,
        "status": order.status,
    }


@router.post("/menu", status_code=status.HTTP_201_CREATED)
async def add_menu_item(
    payload: MenuItemCreate,
    user: dict = Depends(require_restaurant),
    db: AsyncSession = Depends(get_db),
):
    item = MenuItem(
        restaurant_id=int(user["sub"]),
        name=payload.name,
        description=payload.description,
        image_url=payload.image_url,
        price=payload.price,
        category=payload.category,
    )
    db.add(item)
    await db.commit()
    await db.refresh(item)
    return {
        "id": item.id,
        "public_id": item.public_id,
        "name": item.name,
        "price": str(item.price),
        "image_url": item.image_url,
    }


@router.get("/orders")
async def list_restaurant_orders(
    order_status: str = Query("pending"),
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
    user: dict = Depends(require_restaurant),
    db: AsyncSession = Depends(get_db),
):
    # Uses idx_orders_restaurant_status
    stmt = (
        select(
            Order.id,
            Order.public_id,
            Order.customer_id,
            Customer.public_id.label("customer_public_id"),
            Order.status,
            Order.total_amount,
            Order.created_at,
        )
        .join(Customer, Customer.id == Order.customer_id)
        .where(Order.restaurant_id == int(user["sub"]), Order.status == order_status)
        .order_by(Order.created_at.desc())
        .limit(limit)
        .offset(offset)
    )
    return list((await db.execute(stmt)).mappings().all())


@router.websocket("/ws/restaurant/{restaurant_id}")
async def restaurant_orders_ws(websocket: WebSocket, restaurant_id: int):
    room = f"restaurant:{restaurant_id}"
    await manager.connect(room, websocket)
    try:
        while True:
            await websocket.receive_text()
    except (WebSocketDisconnect, RuntimeError):
        manager.disconnect(room, websocket)


@router.websocket("/ws/orders/{order_id}")
async def order_updates_ws(
    websocket: WebSocket,
    order_id: int,
    db: AsyncSession = Depends(get_db),
):
    room = f"order:{order_id}"
    await manager.connect(room, websocket)
    try:
        while True:
            data = await websocket.receive_json()
            new_status = data.get("status")
            if not isinstance(new_status, str) or not new_status:
                await websocket.send_json({"error": "Invalid status payload"})
                continue

            order = await db.get(Order, order_id)
            if not order:
                await websocket.send_json({"error": "Order not found"})
                continue

            role = "rider" if new_status in {"picked_up", "delivered"} else "restaurant"
            try:
                validate_transition(order.status, new_status, role)
            except HTTPException as exc:
                await websocket.send_json({"error": exc.detail})
                continue

            order.status = new_status
            await db.commit()
            await db.refresh(order)

            if new_status == "ready":
                await enqueue_order_ready(websocket.app.state.dispatch_redis, order.id)

            await broadcast_order_event(order, event="order.status_updated")
    except (WebSocketDisconnect, RuntimeError):
        manager.disconnect(room, websocket)


