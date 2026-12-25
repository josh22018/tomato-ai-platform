"""Per-key request limits and per-team monthly budgets, kept in Redis.

Each check is one Lua script. Redis runs a script without interruption, so two requests
cannot both take the last free slot. If Redis is down we allow the request: a limiter
outage must not become an LLM outage.
"""

import logging
import math
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from redis.asyncio import Redis
from redis.exceptions import RedisError

from shared.errors import ApiError

logger = logging.getLogger("gateway.limits")

IST = timezone(timedelta(hours=5, minutes=30))
BUDGET_KEY_LIFETIME_SECONDS = 40 * 24 * 3600  # longer than any month
ALL_EVAL_TEAMS = "all-eval-teams"
NO_TOKEN_LIMIT = 10**15
MICRO = 1_000_000  # rupees are stored as whole millionths, because adding floats drifts

# A sorted set holds the time of each request in the last 60 seconds.
# Returns 0 if allowed, otherwise the milliseconds until a slot is free.
RPM_SCRIPT = """
local time = redis.call('TIME')
local now_ms = time[1] * 1000 + math.floor(time[2] / 1000)
redis.call('ZREMRANGEBYSCORE', KEYS[1], 0, now_ms - 60000)
if redis.call('ZCARD', KEYS[1]) >= tonumber(ARGV[1]) then
    local oldest = redis.call('ZRANGE', KEYS[1], 0, 0, 'WITHSCORES')
    if #oldest == 0 then return 60000 end
    return tonumber(oldest[2]) + 60000 - now_ms
end
redis.call('ZADD', KEYS[1], now_ms, ARGV[2])
redis.call('PEXPIRE', KEYS[1], 60000)
return 0
"""

# Adds the estimate if it fits. Returns 'ok', or the name of the budget that is used up.
RESERVE_SCRIPT = """
local spent_inr = tonumber(redis.call('HGET', KEYS[1], 'micro_inr') or 0)
local spent_tokens = tonumber(redis.call('HGET', KEYS[1], 'tokens') or 0)
if spent_inr + ARGV[1] > tonumber(ARGV[3]) then return 'rupee' end
if spent_tokens + ARGV[2] > tonumber(ARGV[4]) then return 'token' end
redis.call('HINCRBY', KEYS[1], 'micro_inr', ARGV[1])
redis.call('HINCRBY', KEYS[1], 'tokens', ARGV[2])
redis.call('EXPIRE', KEYS[1], ARGV[5])
return 'ok'
"""


@dataclass(frozen=True)
class Reservation:
    """What we added to the budget before the call. Settling replaces it with the real numbers."""

    key: str
    micro_inr: int
    tokens: int


class Limiter:
    def __init__(self, redis: Redis):
        self.redis = redis
        self.rpm_script = redis.register_script(RPM_SCRIPT)
        self.reserve_script = redis.register_script(RESERVE_SCRIPT)

    async def check_rpm(self, key_id: int, rpm_limit: int) -> None:
        try:
            wait_ms = await self.rpm_script(keys=[f"rpm:{key_id}"], args=[rpm_limit, uuid.uuid4().hex])
        except RedisError as error:
            logger.warning("Redis failed, request limit not enforced: %s", error)
            return
        if wait_ms > 0:
            raise ApiError(
                429,
                f"This API key is limited to {rpm_limit} requests per minute.",
                "rate_limit_error",
                "rate_limit_exceeded",
                headers={"Retry-After": str(math.ceil(wait_ms / 1000))},
            )

    async def reserve_budget(
        self,
        owner: int | str,
        budget_inr: float,
        budget_tokens: int,
        estimated_inr: float,
        estimated_tokens: int,
    ) -> Reservation:
        """`owner` is a team ID, or ALL_EVAL_TEAMS for the budget that eval teams share."""
        now = datetime.now(IST)
        key = f"budget:{owner}:{now:%Y%m}"
        estimated_micro_inr = to_micro(estimated_inr)
        limits = [to_micro(budget_inr), budget_tokens, BUDGET_KEY_LIFETIME_SECONDS]
        try:
            result = await self.reserve_script(
                keys=[key], args=[estimated_micro_inr, estimated_tokens, *limits]
            )
        except RedisError as error:
            logger.warning("Redis failed, budget not enforced: %s", error)
            return Reservation(key, 0, 0)
        if result != "ok":
            whose = "The shared" if owner == ALL_EVAL_TEAMS else "Your team's"
            raise ApiError(
                429,
                f"{whose} monthly {result} budget is used up, or too low for this request.",
                "insufficient_quota",
                "budget_exceeded",
                headers={"Retry-After": str(seconds_until_next_month(now))},
            )
        return Reservation(key, estimated_micro_inr, estimated_tokens)

    async def settle_budget(self, reservation: Reservation, actual_inr: float, actual_tokens: int) -> None:
        """Replace the estimate with the real cost. A failed or cached request costs 0."""
        try:
            async with self.redis.pipeline() as pipe:
                pipe.hincrby(reservation.key, "micro_inr", to_micro(actual_inr) - reservation.micro_inr)
                pipe.hincrby(reservation.key, "tokens", actual_tokens - reservation.tokens)
                pipe.expire(reservation.key, BUDGET_KEY_LIFETIME_SECONDS)
                await pipe.execute()
        except RedisError as error:
            logger.warning("Redis failed, %.6f INR not recorded: %s", actual_inr, error)


def to_micro(rupees: float) -> int:
    return round(float(rupees) * MICRO)


def seconds_until_next_month(now: datetime) -> int:
    next_month = (now.replace(day=1) + timedelta(days=32)).replace(
        day=1, hour=0, minute=0, second=0, microsecond=0
    )
    return math.ceil((next_month - now).total_seconds())
