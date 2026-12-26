import asyncio
from datetime import datetime, timezone
import logging
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from connectionDB import settings
from module.dispatch import DispatchOffer
from module.restaurant import Order, Restaurant
from module.rider import Rider

logger = logging.getLogger(__name__)


async def get_order_snapshot(db: AsyncSession, order_id: int) -> dict | None:
    order = await db.get(Order, order_id)
    if not order:
        return None
    restaurant = await db.get(Restaurant, order.restaurant_id)
    rider = await db.get(Rider, order.rider_id) if order.rider_id else None
    offers = list(
        (
            await db.execute(
                select(DispatchOffer)
                .where(DispatchOffer.order_id == order_id)
                .order_by(DispatchOffer.created_at.desc())
            )
        )
        .scalars()
        .all()
    )
    return {
        "order": order,
        "restaurant": restaurant,
        "rider": rider,
        "offers": offers,
    }


def classify_delay_reason(snapshot: dict) -> str:
    order: Order = snapshot["order"]
    offers: list[DispatchOffer] = snapshot["offers"]
    status = order.status

    if status in {"DELIVERED", "delivered"}:
        return "DELIVERED"
    if status in {"CANCELLED", "cancelled"}:
        return "CANCELLED"
    if status in {"PLACED", "pending"}:
        return "WAITING_PAYMENT"
    if status in {"ACCEPTED", "confirmed", "preparing"}:
        created_at = order.created_at
        if created_at and created_at.tzinfo is None:
            created_at = created_at.replace(tzinfo=timezone.utc)
        if created_at and (datetime.now(timezone.utc) - created_at).total_seconds() > 900:
            return "KITCHEN_PREP_DELAY"
        return "ON_TRACK"
    if status in {"READY", "ready"} and order.rider_id is None:
        if any(o.status == "expired" for o in offers):
            return "OFFER_TIMEOUT"
        return "NO_RIDER_AVAILABLE"
    if status in {"PICKED_UP", "picked_up"} or order.rider_id is not None:
        return "RIDER_EN_ROUTE"
    return "ON_TRACK"


def _build_fallback_answer(question: str, snapshot: dict, delay_reason: str) -> str:
    order: Order = snapshot["order"]
    rider: Rider | None = snapshot["rider"]
    eta = f"{order.eta_minutes} minutes" if order.eta_minutes is not None else "unavailable"
    rider_text = f"Rider {rider.name} is assigned." if rider else "No rider is assigned yet."
    return (
        f"Order #{order.id} is currently in status '{order.status}' "
        f"(delay_reason: {delay_reason}). {rider_text} Estimated ETA: {eta}. "
        f"Question reviewed: {question}"
    )


async def answer_support_question(
    db: AsyncSession,
    order_id: int,
    question: str,
) -> dict:
    snapshot = await get_order_snapshot(db, order_id)
    if not snapshot:
        return {
            "order_id": order_id,
            "status": "NOT_FOUND",
            "delay_reason": "ORDER_NOT_FOUND",
            "answer": f"Order #{order_id} was not found.",
            "used_llm": False,
        }

    delay_reason = classify_delay_reason(snapshot)
    order: Order = snapshot["order"]
    rider: Rider | None = snapshot["rider"]
    fallback_answer = _build_fallback_answer(question, snapshot, delay_reason)

    api_key = settings.GEMINI_API_KEY
    used_llm = False
    answer = fallback_answer

    if api_key:
        try:
            from google import genai

            client = genai.Client(api_key=api_key)
            prompt = (
                "You are Tomato Live delivery support. Answer concisely using ONLY these real DB facts.\n"
                f"order_id={order.id}\n"
                f"status={order.status}\n"
                f"rider_assigned={bool(rider)}\n"
                f"rider_name={rider.name if rider else None}\n"
                f"eta_minutes={order.eta_minutes}\n"
                f"offers_count={len(snapshot['offers'])}\n"
                f"delay_reason={delay_reason}\n"
                f"customer_question={question}\n"
            )
            response = await asyncio.to_thread(
                client.models.generate_content,
                model="gemini-2.5-flash",
                contents=prompt,
            )
            if response and getattr(response, "text", None):
                answer = response.text.strip()
                used_llm = True
        except Exception:
            logger.exception("Gemini support call failed; falling back to grounded DB answer")

    return {
        "order_id": order.id,
        "status": order.status,
        "delay_reason": delay_reason,
        "eta_minutes": order.eta_minutes,
        "rider_id": order.rider_id,
        "offers_count": len(snapshot["offers"]),
        "answer": answer,
        "used_llm": used_llm,
    }
