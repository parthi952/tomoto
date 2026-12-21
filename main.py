from fastapi import Depends, FastAPI, HTTPException
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from App.admin.router import router as admin_router
from App.customer.router import router as customer_router
from App.restaurant.router import router as restaurant_router
from App.rider.router import router as rider_router
from connectionDB import get_db

app = FastAPI(title="tomato-pulse API")

app.include_router(admin_router)
app.include_router(customer_router)
app.include_router(restaurant_router)
app.include_router(rider_router)


@app.get("/health")
async def health_check(db: AsyncSession = Depends(get_db)):
    try:
        await db.execute(text("SELECT 1"))
        return {"status": "ok", "database": "connected"}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Database connection failed: {exc}")
