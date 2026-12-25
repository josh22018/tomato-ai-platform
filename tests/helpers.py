import copy

from gateway.auth import TeamContext
from gateway.limits import Reservation
from gateway.providers.base import ErrorKind, Provider, ProviderError
from gateway.routing import RoutePolicy
from shared.errors import ApiError
from shared.pricing import DEFAULT_ROUTE_MODELS

ANSWER = {
    "choices": [{"index": 0, "message": {"role": "assistant", "content": "hi"}, "finish_reason": "stop"}],
    "usage": {"prompt_tokens": 5, "completion_tokens": 1, "total_tokens": 6},
}
CHUNKS = [
    {"choices": [{"index": 0, "delta": {"role": "assistant"}, "finish_reason": None}]},
    {"choices": [{"index": 0, "delta": {"content": "hi"}, "finish_reason": None}]},
    {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
    {"choices": [], "usage": ANSWER["usage"]},
]


def error(kind: ErrorKind, retry_after: float | None = None) -> ProviderError:
    return ProviderError(kind, kind.value, retry_after)


def make_team(**changes) -> TeamContext:
    values = {
        "team_id": 1,
        "team_name": "test",
        "key_id": 1,
        "routes": {"default": RoutePolicy("default", "cheapest", DEFAULT_ROUTE_MODELS)},
        "is_eval": False,
        "rpm_limit": 60,
        "budget_inr": 20.0,
        "budget_tokens": 1_000_000,
        "blocked_topics": [],
        "cache_enabled": True,
        "cache_threshold": 0.95,
        "cache_ttl_seconds": 3600,
        "cache_max_temperature": 0.0,
    }
    return TeamContext(**{**values, **changes})


class FakeLimiter:
    """Allows everything and remembers what was settled."""

    def __init__(self):
        self.settled: list[tuple[float, int]] = []
        self.empty_budgets: list[int | str] = []

    async def check_rpm(self, key_id, rpm_limit):
        pass

    async def reserve_budget(self, owner, budget_inr, budget_tokens, estimated_inr, estimated_tokens):
        if owner in self.empty_budgets:
            raise ApiError(429, "used up", "insufficient_quota", "budget_exceeded")
        return Reservation("budget", 0, 0)

    async def settle_budget(self, reservation, actual_inr, actual_tokens):
        self.settled.append((actual_inr, actual_tokens))


class FakeCache:
    """Finds only exactly the same key. The real matching is tested in test_cache.py."""

    def __init__(self):
        self.entries = {}

    async def find(self, key, threshold):
        return self.entries.get(key)

    async def store(self, key, answer, ttl_seconds):
        self.entries[key] = answer


class ScriptedProvider(Provider):
    """Raises the given errors, one per call, then succeeds. Remembers every call."""

    def __init__(self, name: str, errors: list[ProviderError] | None = None):
        self.name = name
        self.errors = list(errors or [])
        self.calls: list[str] = []
        self.payloads: list[dict] = []
        self.fail_after_chunks: int | None = None
        self.answers: list[str] = []  # texts for complete(), one per call; "hi" when empty

    def _next_call(self, payload: dict, model: str) -> None:
        self.calls.append(model)
        self.payloads.append(payload)
        if self.errors:
            raise self.errors.pop(0)

    async def complete(self, payload: dict, model: str) -> dict:
        self._next_call(payload, model)
        response = copy.deepcopy(ANSWER)
        if self.answers:
            response["choices"][0]["message"]["content"] = self.answers.pop(0)
        return response

    async def stream(self, payload: dict, model: str):
        self._next_call(payload, model)
        for index, chunk in enumerate(CHUNKS):
            if index == self.fail_after_chunks:
                raise error(ErrorKind.UNAVAILABLE)
            yield copy.deepcopy(chunk)
