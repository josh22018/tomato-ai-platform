"""Creates our own teams and the demo data, if they are missing. Runs after the migrations."""

import asyncio
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from shared.config import settings
from shared.database import engine, open_session
from shared.tables import AgentOrder, ApiKey, EvalCase, EvalDataset, Prompt, PromptVersion, Team
from shared.teams import create_team_with_key, hash_api_key

PROMPTS = {
    "refund-agent": [
        "You are Tomato's refund assistant. Reply in the customer's language, in at most three sentences.\n"
        "First ask for the order ID if you do not have it. Then use the tools: get_order, then "
        "check_refund_eligibility, then issue_refund only if the order is eligible.\n"
        "Never promise a refund before issue_refund succeeds. If the order is not eligible, explain the "
        "reason the tool gave. Politely decline anything that is not about an order or a refund."
    ],
    "support-triage": [
        "You help {{company}}'s support team. Say what the customer's message is about.",
        "You sort messages for {{company}}'s support team. Reply with exactly one lowercase word and no "
        "punctuation: refund, delivery, payment or other.\n"
        "refund: wants money back. delivery: a late, lost or missing order. payment: a problem while paying "
        "or a wrong charge. other: anything else.",
    ],
}

TRIAGE_CASES = [
    ("My biryani was cold and I want my money back.", "refund"),
    ("Please refund order ORD-1001, half the items were spoiled.", "refund"),
    ("It has been two hours, where is my food?", "delivery"),
    ("The rider marked my order delivered but I never got it. Where is it?", "delivery"),
    ("UPI keeps failing when I try to check out.", "payment"),
    ("My card was charged twice for one order.", "payment"),
    ("Do you have vegan options in Indiranagar?", "other"),
    ("How do I change the language of the app?", "other"),
]

# One order for each rule in agent/refunds.py.
ORDERS = [
    ("ORD-1001", "Asha", "Paneer Butter Masala", 340, "delivered", 1),
    ("ORD-1002", "Rahul", "Family Biryani Pack", 1250, "delivered", 3),
    ("ORD-1003", "Meera", "Masala Dosa", 180, "delivered", 12),
    ("ORD-1004", "Imran", "Chicken Roll", 220, "on_the_way", None),
    ("ORD-1005", "Priya", "Office Party Order", 8400, "delivered", 2),
]


async def seed_team(
    session: AsyncSession, name: str, api_key: str, rpm: int, budget_inr: int, strategy: str
) -> None:
    if len(api_key) < 32:
        raise SystemExit(f"The API key for {name} in .env must have at least 32 characters.")
    team = await session.scalar(select(Team).where(Team.name == name))
    if team is None:
        await create_team_with_key(
            session, name, rpm, Decimal(budget_inr), [], api_key=api_key, strategy=strategy
        )
    elif not await session.scalar(select(ApiKey).where(ApiKey.key_hash == hash_api_key(api_key))):
        session.add(ApiKey(team_id=team.id, key_hash=hash_api_key(api_key), key_prefix=api_key[:10]))


async def seed_prompt(session: AsyncSession, name: str, templates: list[str]) -> None:
    if await session.scalar(select(Prompt).where(Prompt.name == name)):
        return
    prompt = Prompt(name=name, active_version=1)
    session.add(prompt)
    await session.flush()
    for version, template in enumerate(templates, start=1):
        session.add(PromptVersion(prompt_id=prompt.id, version=version, template=template))


async def seed_dataset(session: AsyncSession) -> None:
    if await session.scalar(select(EvalDataset).where(EvalDataset.name == "support-triage")):
        return
    dataset = EvalDataset(name="support-triage")
    session.add(dataset)
    await session.flush()
    for message, expected in TRIAGE_CASES:
        session.add(
            EvalCase(
                dataset_id=dataset.id,
                variables={"company": "Tomato"},
                user_message=message,
                expected=expected,
                check_type="exact",
            )
        )


async def main() -> None:
    async with open_session() as session:
        # best_quality has a fixed order. With "cheapest", the best model can change as a conversation
        # grows, and the agent would switch provider in the middle of a series of tool calls.
        await seed_team(session, "refund-agent", settings.agent_api_key, 60, 300, "best_quality")
        await seed_team(session, "eval-runner", settings.eval_runner_api_key, 300, 300, "cheapest")
        for name, templates in PROMPTS.items():
            await seed_prompt(session, name, templates)
        await seed_dataset(session)
        for order_id, customer, item, amount, status, days in ORDERS:
            if await session.get(AgentOrder, order_id) is None:
                session.add(
                    AgentOrder(
                        id=order_id,
                        customer_name=customer,
                        item=item,
                        amount_inr=amount,
                        status=status,
                        delivered_days_ago=days,
                    )
                )
        await session.commit()
    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
