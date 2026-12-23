"""Creating teams and API keys. Used by the eval hook now and the admin UI later."""

import hashlib
import secrets
from decimal import Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from shared.pricing import DEFAULT_ROUTE_MODELS
from shared.tables import ApiKey, Route, Team


def generate_api_key() -> str:
    return "tmt_" + secrets.token_urlsafe(32)


def hash_api_key(api_key: str) -> str:
    """SHA-256 is enough because the key is 256 random bits, not a guessable password."""
    return hashlib.sha256(api_key.encode()).hexdigest()


async def create_team_with_key(
    session: AsyncSession,
    name: str,
    rpm_limit: int,
    budget_inr: Decimal,
    blocked_topics: list[str],
    is_eval: bool = False,
    api_key: str | None = None,
    strategy: str = "cheapest",
) -> str:
    """Create a team, its default route and one key. Returns the key, which is never readable again.

    A new key is generated unless `api_key` is given.
    """
    team = Team(
        name=name,
        rpm_limit=rpm_limit,
        budget_inr=budget_inr,
        blocked_topics=blocked_topics,
        is_eval=is_eval,
    )
    session.add(team)
    await session.flush()  # assigns team.id

    api_key = api_key or generate_api_key()
    session.add(ApiKey(team_id=team.id, key_hash=hash_api_key(api_key), key_prefix=api_key[:10]))
    session.add(Route(team_id=team.id, name="default", strategy=strategy, models=DEFAULT_ROUTE_MODELS))
    await session.commit()
    return api_key
