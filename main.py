import asyncio
from contextlib import asynccontextmanager, suppress
from fastapi import Depends, FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from App.admin.router import router as admin_router
from App.api.router import router as api_router
from App.customer.router import router as customer_router
from App.restaurant.router import router as restaurant_router
from App.rider.router import router as rider_router
from connectionDB import Base, engine, get_db, settings
from module import dispatch as _dispatch_models  # noqa: F401
from service.dispatch import ensure_dispatch_group, run_dispatch_worker
from service.websoket import manager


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
            "ALTER TABLE riders ADD COLUMN IF NOT EXISTS capacity INTEGER NOT NULL DEFAULT 1",
            "ALTER TABLE riders ADD COLUMN IF NOT EXISTS active_orders_count INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE orders ADD COLUMN IF NOT EXISTS idempotency_key VARCHAR(128)",
            "ALTER TABLE orders ADD COLUMN IF NOT EXISTS eta_minutes INTEGER",
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_orders_idempotency_key ON orders (idempotency_key) WHERE idempotency_key IS NOT NULL",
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
                "'rider_assigned', 'picked_up', 'delivered', 'cancelled', "
                "'PLACED', 'ACCEPTED', 'READY', 'PICKED_UP', 'DELIVERED', 'CANCELLED'))"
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
    allow_origins=["*"],
    allow_origin_regex=".*",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(HTTPException)
async def http_exception_handler(_: Request, exc: HTTPException):
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "detail": exc.detail,
            "error": {
                "code": exc.status_code,
                "message": str(exc.detail),
                "details": None,
            },
        },
    )


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(_: Request, exc: RequestValidationError):
    return JSONResponse(
        status_code=422,
        content={
            "detail": exc.errors(),
            "error": {
                "code": 422,
                "message": "Request validation failed",
                "details": exc.errors(),
            },
        },
    )


@app.exception_handler(Exception)
async def unhandled_exception_handler(_: Request, exc: Exception):
    return JSONResponse(
        status_code=500,
        content={
            "detail": "Internal server error",
            "error": {
                "code": 500,
                "message": "Internal server error",
                "details": None,
            },
        },
    )


app.include_router(admin_router)
app.include_router(api_router)
app.include_router(customer_router)
app.include_router(restaurant_router)
app.include_router(rider_router)


@app.websocket("/ws/orders/{order_id}")
async def root_order_updates_ws(websocket: WebSocket, order_id: int):
    room = f"order:{order_id}"
    await manager.connect(room, websocket)
    try:
        while True:
            await websocket.receive_text()
    except (WebSocketDisconnect, RuntimeError):
        manager.disconnect(room, websocket)


@app.get("/health")
async def health_check(db: AsyncSession = Depends(get_db)):
    try:
        await db.execute(text("SELECT 1"))
        return {"status": "ok", "database": "connected"}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Database connection failed: {exc}")
