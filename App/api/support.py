import logging
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from google import genai
from google.genai import errors, types
from sqlalchemy.ext.asyncio import AsyncSession

from App.api.schemas import SupportAskInput, SupportAskOutput
from App.api.orders import authorize_order_access, get_order_by_identifier
from connectionDB import get_db, settings
from middleware.auth import get_current_user
from service.order_state import normalize_order_status

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/support", tags=["Support"])


def _tool_declarations() -> list[types.FunctionDeclaration]:
    order_id_schema = types.Schema(type=types.Type.STRING, description="Numeric or public UUID order ID")
    parameters = types.Schema(
        type=types.Type.OBJECT,
        properties={"order_id": order_id_schema},
        required=["order_id"],
    )
    return [
        types.FunctionDeclaration(
            name="get_order_status",
            description="Read the current status and elapsed time for an order.",
            parameters=parameters,
        ),
        types.FunctionDeclaration(
            name="classify_order_delay",
            description="Use the order's current stage and time in that stage to classify its delay reason.",
            parameters=parameters,
        ),
    ]


async def _run_support_tool(
    name: str,
    args: dict[str, Any],
    db: AsyncSession,
    user: dict,
) -> dict[str, Any]:
    order_id = args.get("order_id")
    if not isinstance(order_id, str) or not order_id:
        return {"error": "order_id is required"}
    try:
        order = await get_order_by_identifier(order_id, db)
    except HTTPException as exc:
        if exc.status_code == 404:
            return {"error": "Order not found"}
        raise
    authorize_order_access(order, user)

    status = normalize_order_status(order.status)
    minutes_in_stage = max(
        0,
        int((datetime.now(timezone.utc) - order.updated_at).total_seconds() // 60),
    )
    if name == "get_order_status":
        return {
            "order_id": order.id,
            "status": status,
            "minutes_in_current_status": minutes_in_stage,
        }
    if name == "classify_order_delay":
        stage_limits = {
            "PLACED": (10, "awaiting restaurant acceptance"),
            "ACCEPTED": (25, "restaurant preparation"),
            "READY": (15, "waiting for rider pickup"),
            "PICKED_UP": (45, "delivery in transit"),
        }
        threshold, reason = stage_limits.get(status, (0, "no active delivery delay"))
        delayed = status in stage_limits and minutes_in_stage > threshold
        return {
            "order_id": order.id,
            "status": status,
            "minutes_in_current_status": minutes_in_stage,
            "delayed": delayed,
            "reason": reason if delayed else "within expected time",
        }
    return {"error": "Unknown support tool"}


@router.post("/ask", response_model=SupportAskOutput)
async def ask_support(
    payload: SupportAskInput,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    if not settings.GEMINI_API_KEY:
        raise HTTPException(status_code=503, detail="Support AI is not configured")

    client = genai.Client(api_key=settings.GEMINI_API_KEY)
    config = types.GenerateContentConfig(
        system_instruction=(
            "You are a delivery support assistant. Use the provided database tools for order facts. "
            "Never invent order status, timings, or delay reasons. Do not request or disclose personal data."
        ),
        tools=[types.Tool(function_declarations=_tool_declarations())],
        automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
    )
    question = payload.question
    if payload.order_id:
        question = f"Order ID: {payload.order_id}\nCustomer question: {payload.question}"

    tools_used: list[str] = []
    try:
        chat = client.aio.chats.create(model=settings.GEMINI_MODEL, config=config)
        response = await chat.send_message(question)
        for _ in range(3):
            function_calls = response.function_calls or []
            if not function_calls:
                break
            function_responses = []
            for call in function_calls:
                if not call.name:
                    continue
                result = await _run_support_tool(call.name, dict(call.args or {}), db, user)
                tools_used.append(call.name)
                function_responses.append(
                    types.Part.from_function_response(
                        name=call.name,
                        response=result,
                        id=call.id,
                    )
                )
            if not function_responses:
                break
            response = await chat.send_message(function_responses)
        answer = response.text
    except errors.APIError as exc:
        logger.exception("Support AI request failed")
        raise HTTPException(status_code=502, detail="Support AI request failed") from exc
    finally:
        await client.aio.aclose()

    if not answer:
        raise HTTPException(status_code=502, detail="Support AI returned no answer")
    return {"answer": answer, "tools_used": list(dict.fromkeys(tools_used))}
