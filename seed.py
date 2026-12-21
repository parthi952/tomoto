import asyncio
from decimal import Decimal
from passlib.context import CryptContext
from sqlalchemy import select

from connectionDB import AsyncSessionLocal, Base, engine
from module.admin import Admin
from module.customer import Customer
from module.restaurant import MenuItem, Order, OrderItem, Restaurant
from module.rider import Rider

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")


async def seed():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    async with AsyncSessionLocal() as db:
        if await db.scalar(select(Admin.id).limit(1)):
            print("Database already seeded.")
            return

        hashed = pwd_context.hash("password123")

        admin = Admin(name="Super Admin", email="admin@mepto.com", password_hash=hashed)

        customer = Customer(
            name="Aarav Kumar",
            email="customer@mepto.com",
            phone="9876543210",
            password_hash=hashed,
            address="12 MG Road, Chennai",
        )

        restaurant = Restaurant(
            name="Spice Garden",
            email="restaurant@mepto.com",
            phone="9876500001",
            password_hash=hashed,
            cuisine_type="Indian",
            address="45 Anna Salai, Chennai",
            is_open=True,
            rating=Decimal("4.6"),
        )

        rider = Rider(
            name="Vikram Singh",
            email="rider@mepto.com",
            phone="9876500002",
            password_hash=hashed,
            vehicle_type="Bike",
            is_available=True,
        )

        db.add_all([admin, customer, restaurant, rider])
        await db.flush()

        item1 = MenuItem(
            restaurant_id=restaurant.id,
            name="Paneer Butter Masala",
            description="Rich tomato & butter gravy",
            price=Decimal("220.00"),
            category="Main Course",
        )
        item2 = MenuItem(
            restaurant_id=restaurant.id,
            name="Garlic Naan",
            description="Tandoori flatbread with garlic",
            price=Decimal("60.00"),
            category="Breads",
        )
        db.add_all([item1, item2])
        await db.flush()

        order = Order(
            customer_id=customer.id,
            restaurant_id=restaurant.id,
            rider_id=rider.id,
            status="preparing",
            total_amount=Decimal("280.00"),
            delivery_address=customer.address,
        )
        db.add(order)
        await db.flush()

        db.add_all([
            OrderItem(order_id=order.id, menu_item_id=item1.id, quantity=1, unit_price=item1.price),
            OrderItem(order_id=order.id, menu_item_id=item2.id, quantity=1, unit_price=item2.price),
        ])

        await db.commit()
        print("Seeded admin, customer, restaurant, menu items, rider, and sample order.")
        print("Login password for all accounts: password123")


if __name__ == "__main__":
    asyncio.run(seed())
