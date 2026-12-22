import asyncio
from decimal import Decimal
from pathlib import Path
import random
import sys
import time

sys.path.append(str(Path(__file__).resolve().parent.parent))

from passlib.context import CryptContext
from sqlalchemy import select, update
from connectionDB import AsyncSessionLocal, Base, engine
from module.customer import Customer
from module.restaurant import Order, Restaurant
from module.rider import Rider

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

NUM_RIDERS = 1000
NUM_ORDERS = 2000


async def simulate():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    hashed = pwd_context.hash("password123")
    t0 = time.perf_counter()

    async with AsyncSessionLocal() as db:
        customer_id = await db.scalar(select(Customer.id).limit(1))
        restaurant_id = await db.scalar(select(Restaurant.id).limit(1))
        if not customer_id or not restaurant_id:
            print("Run seed.py first so at least 1 customer and 1 restaurant exist.")
            return

        tag = int(time.time())
        riders = [
            Rider(
                name=f"SimRider-{i}",
                email=f"simrider_{tag}_{i}@mepto.com",
                phone=f"99{tag % 10000:04d}{i:04d}",
                password_hash=hashed,
                vehicle_type="Bike",
                is_available=True,
                current_lat=Decimal(f"{13.08 + random.uniform(-0.05, 0.05):.6f}"),
                current_lng=Decimal(f"{80.27 + random.uniform(-0.05, 0.05):.6f}"),
            )
            for i in range(NUM_RIDERS)
        ]
        db.add_all(riders)
        await db.flush()

        orders = [
            Order(
                customer_id=customer_id,
                restaurant_id=restaurant_id,
                rider_id=riders[i % NUM_RIDERS].id,
                status="preparing",
                total_amount=Decimal("25.00"),
                delivery_address=f"{i} Sim Street, Chennai",
            )
            for i in range(NUM_ORDERS)
        ]
        db.add_all(orders)
        await db.commit()

        print(f"Created {NUM_RIDERS} riders and {NUM_ORDERS} orders in {time.perf_counter() - t0:.2f}s")

        # Simulate 1 movement tick for all 1000 riders
        t1 = time.perf_counter()
        for r in riders:
            await db.execute(
                update(Rider)
                .where(Rider.id == r.id)
                .values(
                    current_lat=r.current_lat + Decimal("0.000500"),
                    current_lng=r.current_lng + Decimal("0.000500"),
                )
            )
        await db.commit()
        print(f"Moved {NUM_RIDERS} riders in {time.perf_counter() - t1:.2f}s")


if __name__ == "__main__":
    asyncio.run(simulate())
