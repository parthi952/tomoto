import asyncio
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
import random
import sys
import time

sys.path.append(str(Path(__file__).resolve().parent.parent))

from passlib.context import CryptContext
from redis.asyncio import Redis
from sqlalchemy import select, update

from connectionDB import AsyncSessionLocal, Base, engine, settings
from module.customer import Customer
from module.restaurant import Order, Restaurant
from module.rider import Rider
from service.dispatch import DISPATCH_EVENT, DISPATCH_STREAM, RIDER_GEO_KEY

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

NUM_RIDERS = 100
NUM_ORDERS = 200
MOVEMENT_TICKS = 10
MOVEMENT_INTERVAL_SECONDS = 0.5


async def simulate():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    hashed = pwd_context.hash("password123")
    t0 = time.perf_counter()
    redis = Redis.from_url(settings.REDIS_URL, decode_responses=True)

    try:
        await redis.ping()
        async with AsyncSessionLocal() as db:
            customer_id = await db.scalar(select(Customer.id).limit(1))
            restaurant = await db.scalar(select(Restaurant).limit(1))
            if not customer_id or not restaurant:
                print("Run seed.py first so at least 1 customer and 1 restaurant exist.")
                return

            center_lat = float(
                restaurant.latitude
                if restaurant.latitude is not None
                else Decimal("13.082700")
            )
            center_lng = float(
                restaurant.longitude
                if restaurant.longitude is not None
                else Decimal("80.270700")
            )
            if restaurant.latitude is None or restaurant.longitude is None:
                restaurant.latitude = Decimal(f"{center_lat:.6f}")
                restaurant.longitude = Decimal(f"{center_lng:.6f}")

            tag = int(time.time())
            riders = [
                Rider(
                    name=f"SimRider-{i}",
                    email=f"simrider_{tag}_{i}@mepto.com",
                    phone=f"89{tag % 10000:04d}{i:04d}",
                    password_hash=hashed,
                    vehicle_type="Bike",
                    capacity=1,
                    is_available=True,
                    current_lat=Decimal(
                        f"{center_lat + random.uniform(-0.05, 0.05):.6f}"
                    ),
                    current_lng=Decimal(
                        f"{center_lng + random.uniform(-0.05, 0.05):.6f}"
                    ),
                )
                for i in range(NUM_RIDERS)
            ]
            db.add_all(riders)
            await db.flush()

            orders = [
                Order(
                    customer_id=customer_id,
                    restaurant_id=restaurant.id,
                    status="READY",
                    total_amount=Decimal("25.00"),
                    delivery_address=f"{i} Sim Street, Chennai",
                    delivery_latitude=Decimal(
                        f"{center_lat + random.uniform(-0.04, 0.04):.6f}"
                    ),
                    delivery_longitude=Decimal(
                        f"{center_lng + random.uniform(-0.04, 0.04):.6f}"
                    ),
                )
                for i in range(NUM_ORDERS)
            ]
            db.add_all(orders)
            await db.commit()

            pipeline = redis.pipeline(transaction=False)
            for order in orders:
                pipeline.xadd(
                    DISPATCH_STREAM,
                    {"event": DISPATCH_EVENT, "order_id": str(order.id)},
                )
            await pipeline.execute()

            print(
                f"Created {NUM_RIDERS} riders and {NUM_ORDERS} READY orders "
                f"in {time.perf_counter() - t0:.2f}s"
            )

            started = time.perf_counter()
            for tick in range(MOVEMENT_TICKS):
                moved_at = datetime.now(timezone.utc)
                movements = []
                pipeline = redis.pipeline(transaction=False)
                for index, rider in enumerate(riders):
                    latitude = center_lat + random.uniform(-0.05, 0.05) + tick * 0.0001
                    longitude = center_lng + random.uniform(-0.05, 0.05) + index * 0.0001
                    movements.append(
                        {
                            "id": rider.id,
                            "current_lat": Decimal(f"{latitude:.6f}"),
                            "current_lng": Decimal(f"{longitude:.6f}"),
                            "last_location_at": moved_at,
                        }
                    )
                    pipeline.geoadd(
                        RIDER_GEO_KEY,
                        [longitude, latitude, str(rider.id)],
                    )
                    pipeline.set(f"rider:location:{rider.id}", "1", ex=60)
                await db.execute(update(Rider), movements)
                await db.commit()
                await pipeline.execute()
                if tick + 1 < MOVEMENT_TICKS:
                    await asyncio.sleep(MOVEMENT_INTERVAL_SECONDS)

            print(
                f"Moved {NUM_RIDERS} riders for {MOVEMENT_TICKS} ticks "
                f"in {time.perf_counter() - started:.2f}s"
            )
    finally:
        await redis.aclose()


if __name__ == "__main__":
    asyncio.run(simulate())
