"""The Lua scripts, against a real Redis: TEST_REDIS_URL=redis://localhost:56379/1"""

import asyncio
import os
import uuid
from datetime import datetime

import pytest
from redis.asyncio import Redis

from gateway.app import connect_to_redis
from gateway.limits import IST, Limiter, seconds_until_next_month
from shared.errors import ApiError

REDIS_URL = os.environ.get("TEST_REDIS_URL", "")
needs_redis = pytest.mark.skipif(not REDIS_URL, reason="set TEST_REDIS_URL to run")


@pytest.fixture
async def limiter():
    redis = Redis.from_url(REDIS_URL, decode_responses=True)
    yield Limiter(redis)
    await redis.aclose()


async def count_allowed(calls) -> int:
    results = await asyncio.gather(*calls, return_exceptions=True)
    assert all(not isinstance(r, Exception) or isinstance(r, ApiError) for r in results)
    return sum(not isinstance(result, ApiError) for result in results)


@needs_redis
async def test_concurrent_requests_cannot_exceed_rpm(limiter):
    key_id = uuid.uuid4().hex
    assert await count_allowed(limiter.check_rpm(key_id, 10) for _ in range(50)) == 10


@needs_redis
@pytest.mark.parametrize("budget_inr, budget_tokens", [(1.0, 10**6), (1000.0, 1000)])
async def test_concurrent_requests_cannot_exceed_either_budget(limiter, budget_inr, budget_tokens):
    team = uuid.uuid4().hex
    calls = [limiter.reserve_budget(team, budget_inr, budget_tokens, 0.1, 100) for _ in range(50)]
    assert await count_allowed(calls) == 10


@needs_redis
async def test_settling_replaces_the_estimate(limiter):
    team = uuid.uuid4().hex
    reservation = await limiter.reserve_budget(team, 1.0, 1000, 1.0, 1000)
    with pytest.raises(ApiError):
        await limiter.reserve_budget(team, 1.0, 1000, 0.1, 1)
    await limiter.settle_budget(reservation, 0.25, 40)
    assert await limiter.redis.hgetall(reservation.key) == {"micro_inr": "250000", "tokens": "40"}


async def test_requests_are_allowed_when_redis_is_down():
    limiter = Limiter(connect_to_redis("redis://127.0.0.1:1/0"))
    await limiter.check_rpm(1, 0)
    reservation = await limiter.reserve_budget(1, 0, 0, 1.0, 100)
    await limiter.settle_budget(reservation, 1.0, 100)


def test_budget_resets_on_the_first_in_india():
    assert seconds_until_next_month(datetime(2026, 12, 31, 23, 59, 0, tzinfo=IST)) == 60
    assert seconds_until_next_month(datetime(2027, 1, 31, 0, 0, 0, tzinfo=IST)) == 24 * 3600
