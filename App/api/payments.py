import hashlib
import hmac
import json
from decimal import Decimal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from connectionDB import get_db, settings
from module.payment import Payment, WebhookEvent
from module.restaurant import Order
from service.order_state import broadcast_order_event, normalize_order_status

router = APIRouter(prefix="/api/payments", tags=["Payments"])


def verify_webhook_signature(body: bytes, signature: str) -> bool:
    secret = settings.PAYMENT_WEBHOOK_SECRET.encode("utf-8")

    # Exact brief format: X-Signature: t=<unix seconds>,v1=<hex HMAC-SHA256(secret, "<t>.<raw body>")>
    if "t=" in signature and "v1=" in signature:
        parts: dict[str, str] = {}
        for item in signature.split(","):
            if "=" in item:
                k, v = item.strip().split("=", 1)
                parts[k.strip()] = v.strip()
        timestamp = parts.get("t")
        supplied_v1 = parts.get("v1")
        if not timestamp or not supplied_v1:
            return False
        signed_payload = timestamp.encode("utf-8") + b"." + body
        expected_v1 = hmac.new(secret, signed_payload, hashlib.sha256).hexdigest()
        return hmac.compare_digest(expected_v1, supplied_v1)

    # Legacy format fallback: X-Signature: sha256=<hex>
    if signature.startswith("sha256="):
        supplied_digest = signature.removeprefix("sha256=")
        expected_digest = hmac.new(secret, body, hashlib.sha256).hexdigest()
        return hmac.compare_digest(expected_digest, supplied_digest)

    return False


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
        raw_payload = json.loads(body)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="Invalid JSON payload") from exc

    if not isinstance(raw_payload, dict):
        raise HTTPException(status_code=422, detail="Payload must be a JSON object")

    event_id = str(raw_payload.get("id") or raw_payload.get("event_id") or "").strip()
    event_type = str(raw_payload.get("type") or "").strip()
    data = raw_payload.get("data") if isinstance(raw_payload.get("data"), dict) else {}
    raw_order_id = data.get("order_id") if data.get("order_id") is not None else raw_payload.get("order_id")
    order_id_str = str(raw_order_id).strip() if raw_order_id is not None else ""

    if not event_id or not event_type or not order_id_str:
        raise HTTPException(
            status_code=422,
            detail="Webhook payload must include id/event_id, type, and order_id",
        )
    if event_type != "payment.succeeded":
        raise HTTPException(status_code=400, detail="Unsupported payment event type")

    try:
        order_public_id = UUID(order_id_str)
    except ValueError:
        order_public_id = None
    order_query = select(Order).with_for_update()
    if order_id_str.isdecimal():
        order_query = order_query.where(Order.id == int(order_id_str))
    elif order_public_id is not None:
        order_query = order_query.where(Order.public_id == order_public_id)
    else:
        raise HTTPException(status_code=422, detail="order_id must be a numeric ID or UUID")

    try:
        inserted_event = await db.execute(
            insert(WebhookEvent)
            .values(
                event_id=event_id,
                event_type=event_type,
                payload=raw_payload,
            )
            .on_conflict_do_nothing(index_elements=[WebhookEvent.event_id])
            .returning(WebhookEvent.id)
        )
        if inserted_event.scalar_one_or_none() is None:
            await db.rollback()
            existing_event = await db.scalar(
                select(WebhookEvent).where(WebhookEvent.event_id == event_id)
            )
            if existing_event is None or existing_event.payload != raw_payload:
                raise HTTPException(status_code=409, detail="Webhook event ID was already used")
            return {"status": "duplicate", "event_id": event_id}

        order = await db.scalar(order_query)
        if order is None:
            raise HTTPException(status_code=404, detail="Order not found")
        current_status = normalize_order_status(order.status)
        if current_status not in {"PLACED", "ACCEPTED"}:
            raise HTTPException(status_code=409, detail="Payment cannot be applied to this order")

        provider_payment_id = data.get("payment_id") or event_id
        amount_value = (
            Decimal(str(data["amount"])) if data.get("amount") is not None else order.total_amount
        )
        payment = await db.scalar(select(Payment).where(Payment.order_id == order.id))
        if payment is None:
            payment = Payment(
                order_id=order.id,
                provider_payment_id=str(provider_payment_id),
                status="SUCCEEDED",
                amount=amount_value,
            )
            db.add(payment)
        elif payment.status != "SUCCEEDED":
            payment.status = "SUCCEEDED"
            payment.provider_payment_id = str(provider_payment_id)

        order.status = "ACCEPTED"
        await db.commit()
        await db.refresh(order)
    except HTTPException:
        await db.rollback()
        raise
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(
            status_code=409,
            detail="Payment event conflicts with an existing payment",
        ) from exc

    await broadcast_order_event(order, event="order.payment_succeeded", db=db)
    return {
        "status": "processed",
        "event_id": event_id,
        "order_id": order.id,
        "order_status": normalize_order_status(order.status),
    }
