from datetime import datetime
from decimal import Decimal
from uuid import UUID, uuid4
from sqlalchemy import BigInteger, Boolean, CheckConstraint, DateTime, Index, Integer, Numeric, String, Text, Uuid, text
from sqlalchemy.orm import Mapped, mapped_column

from connectionDB import Base


class Rider(Base):
    __tablename__ = "riders"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    public_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        default=uuid4,
        server_default=text("gen_random_uuid()"),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    email: Mapped[str] = mapped_column(String(255), nullable=False, unique=True)
    phone: Mapped[str] = mapped_column(String(20), nullable=False, unique=True)
    password_hash: Mapped[str] = mapped_column(Text, nullable=False)
    profile_image_url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    vehicle_type: Mapped[str] = mapped_column(String(40), nullable=False)
    is_available: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("TRUE"))
    capacity: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("1"))
    active_orders_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    current_lat: Mapped[Decimal | None] = mapped_column(Numeric(9, 6), nullable=True)
    current_lng: Mapped[Decimal | None] = mapped_column(Numeric(9, 6), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("NOW()")
    )

    __table_args__ = (
        Index("uq_riders_public_id", "public_id", unique=True),
        CheckConstraint("capacity >= 1", name="ck_riders_capacity_positive"),
        CheckConstraint("active_orders_count >= 0", name="ck_riders_active_orders_non_negative"),
        Index(
            "idx_riders_available",
            "is_available",
            postgresql_where=text("is_available = TRUE"),
        ),
    )
