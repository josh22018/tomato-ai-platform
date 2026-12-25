"""The refund agent's web page and API. It has no provider keys: it can only use the gateway."""

import logging
from collections import Counter
from contextlib import asynccontextmanager
from dataclasses import asdict
from datetime import date
from pathlib import Path
from typing import Literal

import openai
from fastapi import Depends, FastAPI, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import delete, select

from agent.loop import run_agent
from shared.config import settings
from shared.database import open_session
from shared.errors import ApiError, install_error_handlers
from shared.redactor import configure_logging
from shared.tables import AgentOrder, AgentRefund

logger = logging.getLogger("agent")

# The page has no login. Without a limit, one visitor could use up the agent's monthly budget.
MESSAGES_PER_VISITOR_PER_DAY = 200
messages_today: Counter[tuple[date, str]] = Counter()  # (day, IP address) -> number of messages


@asynccontextmanager
async def lifespan(app: FastAPI):
    async with openai.AsyncOpenAI(
        base_url=settings.gateway_url, api_key=settings.agent_api_key, max_retries=1, timeout=60
    ) as client:
        app.state.client = client
        yield


configure_logging()
app = FastAPI(title="Tomato refund agent", lifespan=lifespan)
install_error_handlers(app)


class ChatMessage(BaseModel):
    # Only text from the two sides. A client cannot send fake tool results or system messages.
    role: Literal["user", "assistant"]
    content: str = Field(max_length=2000)


class ChatBody(BaseModel):
    messages: list[ChatMessage] = Field(min_length=1, max_length=30)


def limit_visitor(request: Request) -> None:
    # Caddy sets this header to the visitor's address. It is missing only when Caddy is not used.
    address = request.headers.get("x-forwarded-for", "unknown")
    today = date.today()
    for key in [key for key in messages_today if key[0] != today]:
        del messages_today[key]
    messages_today[(today, address)] += 1
    if messages_today[(today, address)] > MESSAGES_PER_VISITOR_PER_DAY:
        message = "You have reached today's message limit. Please come back tomorrow."
        raise ApiError(429, message, "rate_limit_error", "rate_limit_exceeded")


@app.get("/agent")
async def page() -> FileResponse:
    return FileResponse(Path(__file__).parent / "page.html")


@app.post("/agent/chat", dependencies=[Depends(limit_visitor)])
async def chat(body: ChatBody) -> dict:
    conversation = [message.model_dump() for message in body.messages]
    try:
        return asdict(await run_agent(app.state.client, conversation))
    except openai.APIError as error:
        logger.warning("the gateway call failed: %s", error)
        message = "The assistant is busy. Please try again in a minute."
        raise ApiError(503, message, "api_error", "agent_unavailable") from error


@app.get("/agent/orders")
async def list_orders() -> list[dict]:
    query = (
        select(AgentOrder, AgentRefund.id)
        .outerjoin(AgentRefund, AgentRefund.order_id == AgentOrder.id)
        .order_by(AgentOrder.id)
    )
    async with open_session() as session:
        rows = (await session.execute(query)).all()
    return [
        {
            "id": order.id,
            "item": order.item,
            "amount_inr": float(order.amount_inr),
            "status": order.status,
            "delivered_days_ago": order.delivered_days_ago,
            "refunded": refund_id is not None,
        }
        for order, refund_id in rows
    ]


@app.post("/agent/reset")
async def reset() -> dict:
    """Undo all refunds, so that the demo can be repeated. The orders are mock data."""
    async with open_session() as session:
        await session.execute(delete(AgentRefund))
        await session.commit()
    return {"status": "ok"}


@app.get("/agent/healthz")
async def healthz() -> dict:
    return {"status": "ok"}
