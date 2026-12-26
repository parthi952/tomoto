import asyncio
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
import random
import sys
import time

sys.path.append(str(Path(__file__).resolve().parent.parent))

from passlib.context import CryptContext
from connectionDB import AsyncSessionLocal, Base, engine
from module.customer import Customer
from module.restaurant import MenuItem, Order, OrderItem, Restaurant
from module.rider import Rider

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

NUM_CUSTOMERS = 300
NUM_RESTAURANTS = 150
NUM_RIDERS = 140
PRODUCTS_PER_RESTAURANT = 10
NUM_ORDERS = 7000
ORDER_BATCH_SIZE = 500

BASE_LAT = 13.0827
BASE_LNG = 80.2707

CUISINES = ["South Indian", "North Indian", "Biryani", "Chinese", "Fast Food", "Bakery", "Beverages", "Italian"]
CATEGORIES = ["Starters", "Mains", "Biryani", "Combos", "Drinks", "Desserts", "Bakery", "Specials"]
VEHICLES = ["Bike", "Scooter", "EV Bike"]
DISH_NAMES = [
    "Chicken Biryani",
    "Masala Dosa",
    "Paneer Butter Masala",
    "Gobi Manchurian",
    "Veg Fried Rice",
    "Butter Naan Combo",
    "Mutton Chukka",
    "Filter Coffee",
    "Falooda",
    "Tandoori Chicken",
]
STATUS_WEIGHTS = [
    ("PLACED", 15),
    ("ACCEPTED", 15),
    ("READY", 20),
    ("PICKED_UP", 10),
    ("DELIVERED", 35),
    ("CANCELLED", 5),
]
STATUS_POOL = [status for status, weight in STATUS_WEIGHTS for _ in range(weight)]


def rand_coord(base: float, spread: float = 0.06) -> Decimal:
    return Decimal(f"{base + random.uniform(-spread, spread):.6f}")


async def seed_bulk_dummy() -> None:
    started = time.perf_counter()
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    tag = int(time.time()) % 100000
    hashed_password = pwd_context.hash("password123")
    now = datetime.now(timezone.utc)

    async with AsyncSessionLocal() as db:
        # 1. Customers (300)
        customers = [
            Customer(
                name=f"Customer {i + 1}",
                email=f"cust_{tag}_{i + 1}@mepto.test",
                phone=f"71{tag:05d}{i:03d}",
                password_hash=hashed_password,
                address=f"{i + 1} Anna Nagar, Chennai",
                latitude=rand_coord(BASE_LAT),
                longitude=rand_coord(BASE_LNG),
                is_active=True,
            )
            for i in range(NUM_CUSTOMERS)
        ]
        db.add_all(customers)

        # 2. Restaurants (150)
        restaurants = [
            Restaurant(
                name=f"Kadai {i + 1} - {random.choice(CUISINES)}",
                email=f"rest_{tag}_{i + 1}@mepto.test",
                phone=f"72{tag:05d}{i:03d}",
                password_hash=hashed_password,
                cuisine_type=random.choice(CUISINES),
                address=f"{i + 1} T Nagar, Chennai",
                latitude=rand_coord(BASE_LAT),
                longitude=rand_coord(BASE_LNG),
                is_open=True,
                rating=Decimal(f"{random.uniform(3.6, 5.0):.1f}"),
            )
            for i in range(NUM_RESTAURANTS)
        ]
        db.add_all(restaurants)

        # 3. Riders (140)
        riders = [
            Rider(
                name=f"Rider {i + 1}",
                email=f"rider_{tag}_{i + 1}@mepto.test",
                phone=f"73{tag:05d}{i:03d}",
                password_hash=hashed_password,
                vehicle_type=random.choice(VEHICLES),
                capacity=2,
                is_available=True,
                current_lat=rand_coord(BASE_LAT),
                current_lng=rand_coord(BASE_LNG),
                last_location_at=now,
            )
            for i in range(NUM_RIDERS)
        ]
        db.add_all(riders)
        await db.flush()

        # 4. Menu Items (150 * 10 = 1,500)
        menu_by_restaurant: dict[int, list[MenuItem]] = {}
        all_items: list[MenuItem] = []
        for rest in restaurants:
            rest_items = [
                MenuItem(
                    restaurant_id=rest.id,
                    name=f"{DISH_NAMES[j]} #{j + 1}",
                    description=f"Freshly prepared {DISH_NAMES[j]} from {rest.name}",
                    price=Decimal(f"{random.randint(80, 450)}.00"),
                    category=CATEGORIES[j % len(CATEGORIES)],
                    is_available=True,
                )
                for j in range(PRODUCTS_PER_RESTAURANT)
            ]
            menu_by_restaurant[rest.id] = rest_items
            all_items.extend(rest_items)
        db.add_all(all_items)
        await db.commit()

        # 5. Orders (7,000) in batches with OrderItems
        rider_ids = [r.id for r in riders]
        for start in range(0, NUM_ORDERS, ORDER_BATCH_SIZE):
            batch_size = min(ORDER_BATCH_SIZE, NUM_ORDERS - start)
            batch_orders: list[Order] = []
            batch_meta: list[tuple[list[tuple[int, int, Decimal]], Order]] = []

            for _ in range(batch_size):
                customer = random.choice(customers)
                restaurant = random.choice(restaurants)
                status = random.choice(STATUS_POOL)
                rider_id = (
                    random.choice(rider_ids)
                    if status in {"PICKED_UP", "DELIVERED"}
                    else None
                )
                chosen_items = random.sample(
                    menu_by_restaurant[restaurant.id],
                    k=random.randint(1, 3),
                )
                item_specs: list[tuple[int, int, Decimal]] = []
                total = Decimal("0.00")
                for mi in chosen_items:
                    qty = random.randint(1, 2)
                    total += mi.price * qty
                    item_specs.append((mi.id, qty, mi.price))

                order = Order(
                    customer_id=customer.id,
                    restaurant_id=restaurant.id,
                    rider_id=rider_id,
                    status=status,
                    total_amount=total,
                    delivery_address=customer.address or "Chennai",
                    delivery_latitude=customer.latitude,
                    delivery_longitude=customer.longitude,
                )
                batch_orders.append(order)
                batch_meta.append((item_specs, order))

            db.add_all(batch_orders)
            await db.flush()

            order_items = [
                OrderItem(
                    order_id=order.id,
                    menu_item_id=menu_item_id,
                    quantity=qty,
                    unit_price=unit_price,
                )
                for item_specs, order in batch_meta
                for menu_item_id, qty, unit_price in item_specs
            ]
            db.add_all(order_items)
            await db.commit()
            print(f"Inserted orders: {start + batch_size:,}/{NUM_ORDERS:,}")

    elapsed = time.perf_counter() - started
    print(
        f"\nDone in {elapsed:.2f}s!\n"
        f"- Customers: {NUM_CUSTOMERS}\n"
        f"- Restaurants (Kadai): {NUM_RESTAURANTS}\n"
        f"- Riders: {NUM_RIDERS}\n"
        f"- Products (MenuItems): {NUM_RESTAURANTS * PRODUCTS_PER_RESTAURANT:,}\n"
        f"- Orders: {NUM_ORDERS:,}\n"
        f"- Default password for all seeded users: password123"
    )


if __name__ == "__main__":
    asyncio.run(seed_bulk_dummy())
