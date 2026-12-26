import hashlib
import hmac
import json
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from App.api.schemas import PaymentWebhookEvent
from connectionDB import get_db, settings
from module.payment import Payment, WebhookEvent
from module.restaurant import Order
from service.order_state import broadcast_order_event, normalize_order_status

router = APIRouter(prefix="/api/payments", tags=["Payments"])


def verify_webhook_signature(body: bytes, signature: str) -> bool:
    if not signature.startswith("sha256="):
        return False
    supplied_digest = signature.removeprefix("sha256=")
    expected_digest = hmac.new(
        settings.PAYMENT_WEBHOOK_SECRET.encode("utf-8"),
        body,
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(expected_digest, supplied_digest)


@router.post("/webhook")
async def payment_webhook(
    request: Request,
    signature: str | None = Header(default=None, alias="X-Signature"),
    db: AsyncSession = Depends(get_db),
):
    if not signature:
        raise HTTPException(status_code=401, detail="Missing webhook signature")
    body = await request.body()
    if not verify_webhook_signature(body, signature):
        raise HTTPException(status_code=401, detail="Invalid webhook signature")

    try:
        event = PaymentWebhookEvent.model_validate_json(body)
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=exc.errors()) from exc
    if event.type != "payment.succeeded":
        raise HTTPException(status_code=400, detail="Unsupported payment event type")

    try:
        order_public_id = UUID(event.order_id)
    except ValueError:
        order_public_id = None
    order_query = select(Order).with_for_update()
    if event.order_id.isdecimal():
        order_query = order_query.where(Order.id == int(event.order_id))
    elif order_public_id is not None:
        order_query = order_query.where(Order.public_id == order_public_id)
    else:
        raise HTTPException(status_code=422, detail="order_id must be a numeric ID or UUID")

    try:
        inserted_event = await db.execute(
            insert(WebhookEvent)
            .values(
                event_id=event.event_id,
                event_type=event.type,
                payload=json.loads(body),
            )
            .on_conflict_do_nothing(index_elements=[WebhookEvent.event_id])
            .returning(WebhookEvent.id)
        )
        if inserted_event.scalar_one_or_none() is None:
            await db.rollback()
            existing_event = await db.scalar(
                select(WebhookEvent).where(WebhookEvent.event_id == event.event_id)
            )
            if existing_event is None or existing_event.payload != json.loads(body):
                raise HTTPException(status_code=409, detail="Webhook event ID was already used")
            return {"status": "duplicate", "event_id": event.event_id}

        order = await db.scalar(order_query)
        if order is None:
            raise HTTPException(status_code=404, detail="Order not found")
        current_status = normalize_order_status(order.status)
        if current_status not in {"PLACED", "ACCEPTED"}:
            raise HTTPException(status_code=409, detail="Payment cannot be applied to this order")

        provider_payment_id = event.data.get("payment_id")
        payment = await db.scalar(select(Payment).where(Payment.order_id == order.id))
        if payment is None:
            payment = Payment(
                order_id=order.id,
                provider_payment_id=provider_payment_id,
                status="SUCCEEDED",
                amount=order.total_amount,
            )
            db.add(payment)
        elif payment.status != "SUCCEEDED":
            payment.status = "SUCCEEDED"
            payment.provider_payment_id = provider_payment_id

        order.status = "ACCEPTED"
        await db.commit()
        await db.refresh(order)
    except HTTPException:
        await db.rollback()
        raise
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(status_code=409, detail="Payment event conflicts with an existing payment") from exc

    await broadcast_order_event(order, event="order.payment_succeeded", db=db)
    return {
        "status": "processed",
        "event_id": event.event_id,
        "order_id": order.id,
        "order_status": normalize_order_status(order.status),
    }
