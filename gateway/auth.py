"""Turns `Authorization: Bearer <key>` into a team and its routes."""

import asyncio
import time
from dataclasses import dataclass

from fastapi import Header
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from gateway.routing import RoutePolicy
from shared.database import open_session
from shared.errors import ApiError
from shared.tables import ApiKey, Team
from shared.teams import hash_api_key

CACHE_SECONDS = 10  # a revoked key or changed policy takes effect within this time
CACHE_MAX_KEYS = 10_000


@dataclass(frozen=True)
class TeamContext:
    team_id: int
    team_name: str
    is_eval: bool
    key_id: int
    routes: dict[str, RoutePolicy]
    rpm_limit: int
    budget_inr: float
    budget_tokens: int
    blocked_topics: list[str]
    cache_enabled: bool
    cache_threshold: float
    cache_ttl_seconds: int
    cache_max_temperature: float


# key hash -> (expires at, team). The team is None for an invalid key, so repeats skip the database.
_cache: dict[str, tuple[float, TeamContext | None]] = {}
_loading: dict[str, asyncio.Task] = {}  # lookups that are running now


async def authenticate(authorization: str = Header(default="")) -> TeamContext:
    scheme, _, api_key = authorization.partition(" ")
    if scheme.lower() != "bearer" or not api_key.strip():
        raise invalid_key("Missing API key. Send 'Authorization: Bearer <key>'.")

    key_hash = hash_api_key(api_key.strip())
    expires_at, team = _cache.get(key_hash, (0.0, None))
    if time.monotonic() > expires_at:
        team = await load_team_once(key_hash)
    if team is None:
        raise invalid_key("Invalid API key.")
    return team


async def load_team_once(key_hash: str) -> TeamContext | None:
    """If 50 requests with the same key arrive together, one reads the database and 49 wait for it."""
    if key_hash not in _loading:

        async def load() -> TeamContext | None:
            try:
                team = await load_team(key_hash)
                remember(key_hash, team)
                return team
            finally:
                del _loading[key_hash]

        _loading[key_hash] = asyncio.create_task(load())
    # shield: if one of the waiting requests is cancelled, the others still get their answer.
    return await asyncio.shield(_loading[key_hash])


def remember(key_hash: str, team: TeamContext | None) -> None:
    _cache.pop(key_hash, None)  # so that re-adding it moves it to the end
    if len(_cache) >= CACHE_MAX_KEYS:
        oldest = next(iter(_cache))  # a dict keeps insertion order
        del _cache[oldest]
    _cache[key_hash] = (time.monotonic() + CACHE_SECONDS, team)


async def load_team(key_hash: str) -> TeamContext | None:
    query = (
        select(Team, ApiKey.id)
        .join(ApiKey, ApiKey.team_id == Team.id)
        .where(ApiKey.key_hash == key_hash, ApiKey.revoked_at.is_(None))
        .options(selectinload(Team.routes))
    )
    async with open_session() as session:
        row = (await session.execute(query)).first()
    if row is None:
        return None
    team, key_id = row
    routes = {
        route.name: RoutePolicy(
            route.name, route.strategy, route.models, route.shadow_model, route.shadow_percent
        )
        for route in team.routes
    }
    return TeamContext(
        team_id=team.id,
        team_name=team.name,
        is_eval=team.is_eval,
        key_id=key_id,
        routes=routes,
        rpm_limit=team.rpm_limit,
        budget_inr=float(team.budget_inr),
        budget_tokens=team.budget_tokens,
        blocked_topics=team.blocked_topics,
        cache_enabled=team.cache_enabled,
        cache_threshold=team.cache_threshold,
        cache_ttl_seconds=team.cache_ttl_seconds,
        cache_max_temperature=team.cache_max_temperature,
    )


def invalid_key(message: str) -> ApiError:
    return ApiError(401, message, "authentication_error", "invalid_api_key")
