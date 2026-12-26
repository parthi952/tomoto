import asyncio
import logging
from contextlib import asynccontextmanager, suppress
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.responses import JSONResponse
from fastapi.exceptions import RequestValidationError

from App.admin.router import router as admin_router
from App.api.eval import router as eval_router
from App.api.orders import router as api_orders_router
from App.api.payments import router as payments_router
from App.api.riders import router as api_riders_router
from App.api.support import router as support_router
from App.customer.router import router as customer_router
from App.restaurant.router import router as restaurant_router
from App.rider.router import router as rider_router
from connectionDB import AsyncSessionLocal, Base, engine, get_db, settings
from module import dispatch as _dispatch_models
from module import payment as _payment_models
from service.dispatch import ensure_dispatch_group, enqueue_waiting_orders, run_dispatch_worker

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_: FastAPI):
    async with engine.begin() as conn:
        await conn.execute(text("SELECT pg_advisory_xact_lock(92451029)"))
        await conn.run_sync(Base.metadata.create_all)
        await conn.execute(text("DROP INDEX IF EXISTS uq_dispatch_offer_order_rider"))
        has_dispatch_public_id = await conn.scalar(
            text(
                "SELECT 1 FROM information_schema.columns "
                "WHERE table_name = 'dispatch_offers' AND column_name = 'public_id'"
            )
        )
        if not has_dispatch_public_id:
            for statement in (
                "ALTER TABLE dispatch_offers ADD COLUMN IF NOT EXISTS public_id UUID DEFAULT gen_random_uuid()",
                "UPDATE dispatch_offers SET public_id = gen_random_uuid() WHERE public_id IS NULL",
                "ALTER TABLE dispatch_offers ALTER COLUMN public_id SET DEFAULT gen_random_uuid()",
                "ALTER TABLE dispatch_offers ALTER COLUMN public_id SET NOT NULL",
                "CREATE UNIQUE INDEX IF NOT EXISTS uq_dispatch_offers_public_id ON dispatch_offers (public_id)",
                "ALTER TABLE dispatch_offers ADD COLUMN IF NOT EXISTS attempt INTEGER NOT NULL DEFAULT 1",
                "ALTER TABLE dispatch_offers ADD COLUMN IF NOT EXISTS accepted_at TIMESTAMPTZ",
                "UPDATE dispatch_offers SET status = CASE lower(status) "
                "WHEN 'offered' THEN 'PENDING' WHEN 'accepted' THEN 'ACCEPTED' "
                "WHEN 'expired' THEN 'EXPIRED' WHEN 'declined' THEN 'REJECTED' "
                "ELSE upper(status) END "
                "WHERE status NOT IN ('PENDING', 'ACCEPTED', 'EXPIRED', 'REJECTED')",
                "ALTER TABLE dispatch_offers ALTER COLUMN status SET DEFAULT 'PENDING'",
                "ALTER TABLE dispatch_offers DROP CONSTRAINT IF EXISTS ck_dispatch_offers_status_valid",
                "ALTER TABLE dispatch_offers DROP CONSTRAINT IF EXISTS ck_dispatch_offer_status",
                "ALTER TABLE dispatch_offers ADD CONSTRAINT ck_dispatch_offer_status "
                "CHECK (status IN ('PENDING', 'ACCEPTED', 'EXPIRED', 'REJECTED'))",
                "ALTER TABLE payments ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()",
            ):
                await conn.execute(text(statement))
        await conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS idx_dispatch_offer_order_rider "
                "ON dispatch_offers (order_id, rider_id)"
            )
        )
        for statement in (
            "ALTER TABLE restaurants ADD COLUMN IF NOT EXISTS logo_url VARCHAR(2048)",
            "ALTER TABLE menu_items ADD COLUMN IF NOT EXISTS image_url TEXT",
            "ALTER TABLE menu_items ALTER COLUMN image_url TYPE TEXT",
            "ALTER TABLE customers ADD COLUMN IF NOT EXISTS profile_image_url VARCHAR(2048)",
            "ALTER TABLE riders ADD COLUMN IF NOT EXISTS profile_image_url VARCHAR(2048)",
        ):
            await conn.execute(text(statement))
        for table in ("customers", "restaurants", "riders", "menu_items", "orders"):
            has_public_id = await conn.scalar(
                text(
                    "SELECT 1 FROM information_schema.columns "
                    f"WHERE table_name = '{table}' AND column_name = 'public_id'"
                )
            )
            if not has_public_id:
                for statement in (
                    f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS public_id UUID DEFAULT gen_random_uuid()",
                    f"UPDATE {table} SET public_id = gen_random_uuid() WHERE public_id IS NULL",
                    f"ALTER TABLE {table} ALTER COLUMN public_id SET DEFAULT gen_random_uuid()",
                    f"ALTER TABLE {table} ALTER COLUMN public_id SET NOT NULL",
                    f"CREATE UNIQUE INDEX IF NOT EXISTS uq_{table}_public_id ON {table} (public_id)",
                ):
                    await conn.execute(text(statement))
        async def has_column(table: str, column: str) -> bool:
            return bool(
                await conn.scalar(
                    text(
                        "SELECT 1 FROM information_schema.columns "
                        "WHERE table_name = :t AND column_name = :c"
                    ),
                    {"t": table, "c": column},
                )
            )

        for table, column, ddl in (
            ("orders", "delivery_latitude", "ALTER TABLE orders ADD COLUMN IF NOT EXISTS delivery_latitude NUMERIC(9, 6)"),
            ("orders", "delivery_longitude", "ALTER TABLE orders ADD COLUMN IF NOT EXISTS delivery_longitude NUMERIC(9, 6)"),
            ("orders", "idempotency_key", "ALTER TABLE orders ADD COLUMN IF NOT EXISTS idempotency_key VARCHAR(255)"),
            ("orders", "idempotency_request_hash", "ALTER TABLE orders ADD COLUMN IF NOT EXISTS idempotency_request_hash VARCHAR(64)"),
            ("riders", "capacity", "ALTER TABLE riders ADD COLUMN IF NOT EXISTS capacity INTEGER NOT NULL DEFAULT 1"),
            ("riders", "last_location_at", "ALTER TABLE riders ADD COLUMN IF NOT EXISTS last_location_at TIMESTAMPTZ"),
        ):
            if not await has_column(table, column):
                await conn.execute(text(ddl))

        await conn.execute(
            text(
                "DO $$ DECLARE definition TEXT; BEGIN "
                "SELECT pg_get_constraintdef(oid) INTO definition FROM pg_constraint "
                "WHERE conname = 'ck_orders_status_valid' AND conrelid = 'orders'::regclass; "
                "IF definition IS NULL OR position('PLACED' IN definition) = 0 THEN "
                "ALTER TABLE orders DROP CONSTRAINT IF EXISTS ck_orders_status_valid; "
                "UPDATE orders SET status = CASE lower(status) "
                "WHEN 'pending' THEN 'PLACED' WHEN 'confirmed' THEN 'ACCEPTED' "
                "WHEN 'preparing' THEN 'ACCEPTED' WHEN 'ready' THEN 'READY' "
                "WHEN 'rider_assigned' THEN 'READY' WHEN 'picked_up' THEN 'PICKED_UP' "
                "WHEN 'delivered' THEN 'DELIVERED' WHEN 'cancelled' THEN 'CANCELLED' "
                "ELSE upper(status) END "
                "WHERE status NOT IN ('PLACED', 'ACCEPTED', 'READY', 'PICKED_UP', "
                "'DELIVERED', 'CANCELLED'); "
                "ALTER TABLE orders ADD CONSTRAINT ck_orders_status_valid "
                "CHECK (status IN ('PLACED', 'ACCEPTED', 'READY', 'PICKED_UP', "
                "'DELIVERED', 'CANCELLED')); "
                "END IF; END $$"
            )
        )
        orders_status_default = await conn.scalar(
            text(
                "SELECT column_default FROM information_schema.columns "
                "WHERE table_name = 'orders' AND column_name = 'status'"
            )
        )
        if not orders_status_default or "PLACED" not in orders_status_default:
            await conn.execute(
                text("ALTER TABLE orders ALTER COLUMN status SET DEFAULT 'PLACED'")
            )
        await conn.execute(
            text(
                "DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_constraint "
                "WHERE conname = 'ck_orders_delivery_coordinates_pair' "
                "AND conrelid = 'orders'::regclass) THEN "
                "ALTER TABLE orders ADD CONSTRAINT ck_orders_delivery_coordinates_pair "
                "CHECK ((delivery_latitude IS NULL) = (delivery_longitude IS NULL)); "
                "END IF; END $$"
            )
        )
        await conn.execute(
            text(
                "DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_constraint "
                "WHERE conname = 'ck_riders_capacity_positive' "
                "AND conrelid = 'riders'::regclass) THEN "
                "ALTER TABLE riders ADD CONSTRAINT ck_riders_capacity_positive "
                "CHECK (capacity > 0); END IF; END $$"
            )
        )
        await conn.execute(
            text(
                "CREATE UNIQUE INDEX IF NOT EXISTS uq_orders_customer_idempotency_key "
                "ON orders (customer_id, idempotency_key) WHERE idempotency_key IS NOT NULL"
            )
        )
        await conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS idx_orders_dispatch_ready "
                "ON orders (created_at, id) "
                "WHERE status = 'READY' AND rider_id IS NULL"
            )
        )

    redis_client = Redis.from_url(settings.REDIS_URL, decode_responses=True)
    worker_stop = asyncio.Event()
    worker_task = None
    try:
        await redis_client.ping()
        await ensure_dispatch_group(redis_client)
        async with AsyncSessionLocal() as db:
            page_size = 1000
            offset = 0
            while True:
                queued = await enqueue_waiting_orders(
                    redis_client,
                    db,
                    limit=page_size,
                    offset=offset,
                )
                if queued < page_size:
                    break
                offset += queued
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


@app.exception_handler(StarletteHTTPException)
async def http_error_handler(_: Request, exc: StarletteHTTPException):
    detail = exc.detail
    message = detail if isinstance(detail, str) else "Request failed"
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "error": {
                "code": f"HTTP_{exc.status_code}",
                "message": message,
                "details": detail if not isinstance(detail, str) else None,
            }
        },
        headers=exc.headers,
    )


@app.exception_handler(RequestValidationError)
async def validation_error_handler(_: Request, exc: RequestValidationError):
    from fastapi.encoders import jsonable_encoder

    return JSONResponse(
        status_code=422,
        content={
            "error": {
                "code": "VALIDATION_ERROR",
                "message": "Request validation failed",
                "details": jsonable_encoder(exc.errors()),
            }
        },
    )


@app.exception_handler(Exception)
async def unhandled_error_handler(_: Request, exc: Exception):
    logger.exception("Unhandled request failure", exc_info=exc)
    return JSONResponse(
        status_code=500,
        content={
            "error": {
                "code": "INTERNAL_SERVER_ERROR",
                "message": "An unexpected error occurred",
                "details": None,
            }
        },
    )


allowed_origins = list(
    dict.fromkeys(
        [
            *[
                origin.strip()
                for origin in settings.CORS_ORIGINS.split(",")
                if origin.strip() and origin.strip() != "*"
            ],
            "http://localhost:5173",
            "http://127.0.0.1:5173",
            "https://tomoto-repo.vercel.app",
        ]
    )
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(admin_router)
app.include_router(api_orders_router)
app.include_router(api_riders_router)
app.include_router(eval_router)
app.include_router(payments_router)
app.include_router(support_router)
app.include_router(customer_router)
app.include_router(restaurant_router)
app.include_router(rider_router)


@app.get("/health")
async def health_check(db: AsyncSession = Depends(get_db)):
    try:
        await db.execute(text("SELECT 1"))
        return {"status": "ok", "database": "connected"}
    except SQLAlchemyError as exc:
        logger.exception("Health check database query failed")
        raise HTTPException(status_code=503, detail="Database connection failed") from exc
