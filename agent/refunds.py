"""The refund rules and the three tools. The model asks; this code decides."""

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from shared.database import open_session
from shared.tables import AgentOrder, AgentRefund

REFUND_WINDOW_DAYS = 7
AUTOMATIC_REFUND_LIMIT_INR = 5000


def check_rules(order: AgentOrder, already_refunded: bool) -> tuple[bool, str]:
    """Returns (is eligible, reason)."""
    if already_refunded:
        return False, "This order was already refunded."
    if order.status != "delivered":
        return False, "The order has not been delivered yet."
    if order.delivered_days_ago > REFUND_WINDOW_DAYS:
        return False, f"Refunds are possible only within {REFUND_WINDOW_DAYS} days of delivery."
    if order.amount_inr > AUTOMATIC_REFUND_LIMIT_INR:
        return False, f"Refunds above ₹{AUTOMATIC_REFUND_LIMIT_INR} need approval by a person."
    return True, "The order is eligible for a full refund."


async def get_order(order_id: str) -> dict:
    async with open_session() as session:
        order = await session.get(AgentOrder, normalise(order_id))
    if order is None:
        return {"error": f"There is no order {order_id}."}
    return {
        "order_id": order.id,
        "customer_name": order.customer_name,
        "item": order.item,
        "amount_inr": float(order.amount_inr),
        "status": order.status,
        "delivered_days_ago": order.delivered_days_ago,
    }


async def check_refund_eligibility(order_id: str) -> dict:
    async with open_session() as session:
        order = await session.get(AgentOrder, normalise(order_id))
        if order is None:
            return {"error": f"There is no order {order_id}."}
        refund = await session.scalar(select(AgentRefund).where(AgentRefund.order_id == order.id))
    is_eligible, reason = check_rules(order, already_refunded=refund is not None)
    return {"eligible": is_eligible, "reason": reason}


async def issue_refund(order_id: str, reason: str) -> dict:
    # Checked again here, because the model may skip the check or ignore its answer.
    eligibility = await check_refund_eligibility(order_id)
    if not eligibility.get("eligible"):
        return {"refunded": False, **eligibility}

    async with open_session() as session:
        order = await session.get(AgentOrder, normalise(order_id))
        session.add(AgentRefund(order_id=order.id, amount_inr=order.amount_inr, reason=reason[:500]))
        try:
            await session.commit()
        except IntegrityError:  # another request refunded it a moment ago
            return {"refunded": False, "reason": "This order was already refunded."}
    return {"refunded": True, "order_id": order.id, "amount_inr": float(order.amount_inr)}


def normalise(order_id: str) -> str:
    return order_id.strip().upper()


def describe_tool(name: str, description: str, **parameters: str) -> dict:
    properties = {key: {"type": "string", "description": text} for key, text in parameters.items()}
    schema = {"type": "object", "properties": properties, "required": list(parameters)}
    return {"type": "function", "function": {"name": name, "description": description, "parameters": schema}}


ORDER_ID = "The order ID, for example ORD-1001"

TOOLS = {
    "get_order": get_order,
    "check_refund_eligibility": check_refund_eligibility,
    "issue_refund": issue_refund,
}

TOOL_DESCRIPTIONS = [
    describe_tool("get_order", "Look up an order.", order_id=ORDER_ID),
    describe_tool("check_refund_eligibility", "Check if an order can be refunded.", order_id=ORDER_ID),
    describe_tool(
        "issue_refund",
        "Refund an eligible order in full. This moves money.",
        order_id=ORDER_ID,
        reason="Why the customer wants a refund",
    ),
]
