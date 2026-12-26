from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    DATABASE_URL: str
    REDIS_URL: str = "redis://localhost:6379/0"
    EVAL_MODE: bool = False
    WEBHOOK_SECRET: str = "whsec_aiopen_r2_test"
    GEMINI_API_KEY: str | None = None
    DISPATCH_OFFER_TTL_SECONDS: int = 30
    RIDER_LOCATION_TTL_SECONDS: int = 60
    RIDER_SEARCH_RADIUS_KM: float = 10.0

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


settings = Settings()

engine = create_async_engine(settings.DATABASE_URL, echo=False)

AsyncSessionLocal = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
)


class Base(DeclarativeBase):
    pass


async def get_db():
    async with AsyncSessionLocal() as session:
        yield session
