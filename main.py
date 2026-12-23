import asyncio
from contextlib import asynccontextmanager, suppress
from fastapi import Depends, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from App.admin.router import router as admin_router
from App.customer.router import router as customer_router
from App.restaurant.router import router as restaurant_router
from App.rider.router import router as rider_router
from service.websoket import ws_router
from connectionDB import Base, engine, get_db, settings
from service.dispatch import ensure_dispatch_group, run_dispatch_worker


@asynccontextmanager
async def lifespan(_: FastAPI):
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        for statement in (
            "ALTER TABLE restaurants ADD COLUMN IF NOT EXISTS logo_url VARCHAR(2048)",
            "ALTER TABLE menu_items ADD COLUMN IF NOT EXISTS image_url TEXT",
            "ALTER TABLE menu_items ALTER COLUMN image_url TYPE TEXT",
            "ALTER TABLE customers ADD COLUMN IF NOT EXISTS profile_image_url VARCHAR(2048)",
            "ALTER TABLE riders ADD COLUMN IF NOT EXISTS profile_image_url VARCHAR(2048)",
        ):
            await conn.execute(text(statement))
        for table in ("customers", "restaurants", "riders", "menu_items", "orders"):
            for statement in (
                f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS public_id UUID DEFAULT gen_random_uuid()",
                f"UPDATE {table} SET public_id = gen_random_uuid() WHERE public_id IS NULL",
                f"ALTER TABLE {table} ALTER COLUMN public_id SET DEFAULT gen_random_uuid()",
                f"ALTER TABLE {table} ALTER COLUMN public_id SET NOT NULL",
                f"CREATE UNIQUE INDEX IF NOT EXISTS uq_{table}_public_id ON {table} (public_id)",
            ):
                await conn.execute(text(statement))
        await conn.execute(
            text("ALTER TABLE orders DROP CONSTRAINT IF EXISTS ck_orders_status_valid")
        )
        await conn.execute(
            text(
                "ALTER TABLE orders ADD CONSTRAINT ck_orders_status_valid "
                "CHECK (status IN ('pending', 'confirmed', 'preparing', 'ready', "
                "'picked_up', 'delivered', 'cancelled'))"
            )
        )

    redis_client = Redis.from_url(settings.REDIS_URL, decode_responses=True)
    worker_stop = asyncio.Event()
    worker_task = None
    try:
        await redis_client.ping()
        await ensure_dispatch_group(redis_client)
        app.state.dispatch_redis = redis_client
        worker_task = asyncio.create_task(run_dispatch_worker(redis_client, worker_stop))
        yield
    finally:
        worker_stop.set()
        if worker_task is not None:
            worker_task.cancel()
            with suppress(asyncio.CancelledError):
                await worker_task
        await redis_client.aclose()


app = FastAPI(title="tomato-pulse API", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173","*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(admin_router)
app.include_router(customer_router)
app.include_router(restaurant_router)
app.include_router(rider_router)
app.include_router(ws_router)


@app.get("/health")
async def health_check(db: AsyncSession = Depends(get_db)):
    try:
        await db.execute(text("SELECT 1"))
        return {"status": "ok", "database": "connected"}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Database connection failed: {exc}")
