import asyncio
from decimal import Decimal
import sys
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parent.parent))

from passlib.context import CryptContext
from connectionDB import AsyncSessionLocal, Base, engine
from module.customer import Customer
from module.restaurant import MenuItem, Restaurant
from module.rider import Rider

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

DUMMY_CUSTOMERS = [
    {"name": "Maya Nair", "email": "maya@mepto.com", "phone": "9876511101", "address": "10 Beach Rd, Chennai"},
    {"name": "Liam Rao", "email": "liam@mepto.com", "phone": "9876511102", "address": "22 Park Ave, Chennai"},
    {"name": "Priya Verma", "email": "priya@mepto.com", "phone": "9876511103", "address": "88 Lake View, Chennai"},
]

DUMMY_RESTAURANTS = [
    {"name": "Pasta House", "email": "pasta@mepto.com", "phone": "9876522201", "cuisine_type": "Italian", "address": "5 Cathedral Rd, Chennai", "rating": Decimal("4.5")},
    {"name": "Sushi Bar", "email": "sushi@mepto.com", "phone": "9876522202", "cuisine_type": "Japanese", "address": "19 Nungambakkam, Chennai", "rating": Decimal("4.8")},
    {"name": "Burger Hub", "email": "burger@mepto.com", "phone": "9876522203", "cuisine_type": "American", "address": "34 Velachery, Chennai", "rating": Decimal("4.3")},
]

DUMMY_RIDERS = [
    {"name": "Arjun Das", "email": "arjun@mepto.com", "phone": "9876533301", "vehicle_type": "Bike"},
    {"name": "Karan Mehta", "email": "karan@mepto.com", "phone": "9876533302", "vehicle_type": "Scooter"},
    {"name": "Surya Raj", "email": "surya@mepto.com", "phone": "9876533303", "vehicle_type": "EV Bike"},
]


async def insert_dummy_data():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    hashed = pwd_context.hash("password123")

    async with AsyncSessionLocal() as db:
        for c in DUMMY_CUSTOMERS:
            db.add(Customer(**c, password_hash=hashed))

        restaurants = []
        for r in DUMMY_RESTAURANTS:
            rest = Restaurant(**r, password_hash=hashed, is_open=True)
            db.add(rest)
            restaurants.append(rest)

        for rd in DUMMY_RIDERS:
            db.add(Rider(**rd, password_hash=hashed, is_available=True))

        await db.flush()

        for rest in restaurants:
            db.add_all([
                MenuItem(restaurant_id=rest.id, name=f"{rest.name} Special", price=Decimal("250.00"), category="Specials"),
                MenuItem(restaurant_id=rest.id, name=f"{rest.name} Classic", price=Decimal("180.00"), category="Mains"),
            ])

        await db.commit()
        print("Inserted dummy customers, restaurants, menu items, and riders.")


if __name__ == "__main__":
    asyncio.run(insert_dummy_data())
