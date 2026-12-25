"""Calls models in order until one succeeds: retries, fallback, breaker, cooldowns and chaos."""

import asyncio
import math
import random
import time
from collections.abc import AsyncGenerator, Awaitable, Callable
from dataclasses import dataclass

from gateway.breaker import Admission, CircuitBreaker
from gateway.providers.base import ErrorKind, Provider, ProviderError
from gateway.routing import LatencyTracker
from shared.errors import ApiError
from shared.pricing import MODELS

REQUEST_DEADLINE_SECONDS = 45
FIRST_TOKEN_TIMEOUT_SECONDS = 10

MAX_ATTEMPTS_PER_MODEL = 2
BACKOFF_BASE_SECONDS = 0.2
BACKOFF_MAX_SECONDS = 2.0

RETRY_SAME_MODEL_SECONDS = 1.0  # wait for a 429 only if Retry-After is this short
DEFAULT_COOLDOWN_SECONDS = 10.0
MAX_COOLDOWN_SECONDS = 60.0
MAX_WAIT_FOR_COOLDOWN_SECONDS = 5.0  # longest we hold a request when every model is rate limited
DEFAULT_RETRY_AFTER_SECONDS = 5


@dataclass
class Attempt:
    """One step of the fallback chain, kept for logs and traces."""

    provider: str
    model: str
    outcome: str
    latency_ms: float = 0.0


@dataclass
class StartedStream:
    """A stream that has produced its first real output, so it is safe to send a 200 to the client."""

    first_chunks: list[dict]
    remaining_chunks: AsyncGenerator[dict]


class Dispatcher:
    def __init__(self, providers: dict[str, Provider]):
        self.providers = providers
        self.breakers = {name: CircuitBreaker() for name in providers}
        self.latencies = LatencyTracker()
        self.cooldown_until: dict[str, float] = {}  # model -> time when it may be used again

    async def complete(
        self, payload: dict, models: list[str], chaos_provider: str | None, attempts: list[Attempt]
    ) -> tuple[str, dict]:
        """Returns (model that answered, response)."""

        async def call(provider: Provider, model: str) -> dict:
            return await provider.complete(payload, model)

        return await self._call_with_fallback(call, models, False, chaos_provider, attempts)

    async def start_stream(
        self, payload: dict, models: list[str], chaos_provider: str | None, attempts: list[Attempt]
    ) -> tuple[str, StartedStream]:
        """Returns (model that answered, stream). Fallback is over once this returns."""

        async def call(provider: Provider, model: str) -> StartedStream:
            return await read_until_first_output(provider.stream(payload, model))

        return await self._call_with_fallback(call, models, True, chaos_provider, attempts)

    async def _call_with_fallback(
        self,
        call: Callable[[Provider, str], Awaitable],
        models: list[str],
        streaming: bool,
        chaos_provider: str | None,
        attempts: list[Attempt],
    ) -> tuple:
        failed_providers: set[str] = set()
        rejections: list[ApiError] = []  # refusals that the client should see if nobody can answer
        try:
            async with asyncio.timeout(REQUEST_DEADLINE_SECONDS):
                answer = await self._try_each_model(
                    call, models, streaming, chaos_provider, attempts, failed_providers, rejections
                )
                if answer is None:
                    # If a rate-limited model will be ready soon, one short wait beats an error.
                    wait = self._seconds_until_ready(models, failed_providers)
                    if wait is not None and wait <= MAX_WAIT_FOR_COOLDOWN_SECONDS:
                        await asyncio.sleep(wait)
                        answer = await self._try_each_model(
                            call, models, streaming, chaos_provider, attempts, failed_providers, rejections
                        )
                if answer is not None:
                    return answer
        except TimeoutError:
            attempts.append(Attempt("-", "-", "request_deadline"))

        if rejections:
            raise rejections[0]

        wait = self._seconds_until_ready(models, failed_providers)
        raise ApiError(
            503,
            "All LLM providers failed or are unavailable. Please retry shortly.",
            "api_error",
            "all_providers_failed",
            headers={"Retry-After": str(math.ceil(wait or DEFAULT_RETRY_AFTER_SECONDS))},
        )

    async def _try_each_model(
        self,
        call: Callable[[Provider, str], Awaitable],
        models: list[str],
        streaming: bool,
        chaos_provider: str | None,
        attempts: list[Attempt],
        failed_providers: set[str],
        rejections: list[ApiError],
    ) -> tuple | None:
        """One pass over the models. Returns (model, result), or None if none could answer."""
        for model in models:
            provider = self.providers[MODELS[model].provider]
            if provider.name in failed_providers:
                continue
            if provider.name == chaos_provider:
                # Simulated outage. The breaker is not told, so other requests are unaffected.
                attempts.append(Attempt(provider.name, model, "chaos"))
                failed_providers.add(provider.name)
                continue
            if time.monotonic() < self.cooldown_until.get(model, 0):
                attempts.append(Attempt(provider.name, model, "cooling_down"))
                continue

            try:
                return model, await self._call_with_retry(call, provider, model, streaming, attempts)
            except ProviderError as error:
                if error.kind == ErrorKind.BAD_REQUEST:
                    # Providers differ in what they accept, so another one may still answer.
                    rejections.append(
                        ApiError(400, error.message, "invalid_request_error", "invalid_request")
                    )
                elif error.kind == ErrorKind.MODEL_REJECTED and len(models) == 1:
                    # No fallback was allowed. A 503 would wrongly tell the client to try again.
                    rejections.append(ApiError(422, error.message, "api_error", "model_rejected"))
                if error.kind == ErrorKind.RATE_LIMITED:
                    wait = min(error.retry_after or DEFAULT_COOLDOWN_SECONDS, MAX_COOLDOWN_SECONDS)
                    self.cooldown_until[model] = time.monotonic() + wait
                elif error.kind != ErrorKind.MODEL_REJECTED:
                    failed_providers.add(provider.name)
        return None

    def _seconds_until_ready(self, models: list[str], failed_providers: set[str]) -> float | None:
        """Time until the first rate-limited model may be used again, or None if there is none."""
        now = time.monotonic()
        waits = [
            self.cooldown_until[model] - now
            for model in models
            if self.cooldown_until.get(model, 0) > now and MODELS[model].provider not in failed_providers
        ]
        return min(waits, default=None)

    async def _call_with_retry(
        self, call, provider: Provider, model: str, streaming: bool, attempts: list[Attempt]
    ):
        breaker = self.breakers[provider.name]
        for attempt_number in range(1, MAX_ATTEMPTS_PER_MODEL + 1):
            admission = breaker.admit()
            if admission == Admission.REJECTED:
                attempts.append(Attempt(provider.name, model, "breaker_open"))
                raise ProviderError(ErrorKind.UNAVAILABLE, f"{provider.name}: circuit breaker is open")

            started = time.monotonic()
            try:
                result = await call(provider, model)
            except ProviderError as error:
                attempts.append(Attempt(provider.name, model, error.kind.value, milliseconds_since(started)))
                if error.kind in (ErrorKind.UNAVAILABLE, ErrorKind.TIMEOUT):
                    breaker.record_failure(admission)
                wait = seconds_before_retry(error, attempt_number)
                if wait is None:
                    raise
            else:
                breaker.record_success(admission)
                self.latencies.record(model, streaming, time.monotonic() - started)
                attempts.append(Attempt(provider.name, model, "ok", milliseconds_since(started)))
                return result
            finally:
                breaker.release(admission)

            await asyncio.sleep(wait)


def seconds_before_retry(error: ProviderError, attempt_number: int) -> float | None:
    """How long to wait before retrying the same model, or None to give up on it."""
    if attempt_number == MAX_ATTEMPTS_PER_MODEL:
        return None
    if error.kind == ErrorKind.UNAVAILABLE:
        # Full jitter: a random wait stops many clients from retrying at the same instant.
        return random.uniform(0, min(BACKOFF_MAX_SECONDS, BACKOFF_BASE_SECONDS * 2**attempt_number))
    if error.kind == ErrorKind.RATE_LIMITED and (error.retry_after or 60) <= RETRY_SAME_MODEL_SECONDS:
        return error.retry_after
    return None


async def read_until_first_output(chunks: AsyncGenerator[dict]) -> StartedStream:
    first_chunks = []
    try:
        async with asyncio.timeout(FIRST_TOKEN_TIMEOUT_SECONDS):
            async for chunk in chunks:
                first_chunks.append(chunk)
                if has_output(chunk):
                    return StartedStream(first_chunks, chunks)
    except TimeoutError as error:
        raise ProviderError(ErrorKind.TIMEOUT, "no first token in time") from error
    raise ProviderError(ErrorKind.UNAVAILABLE, "the stream was empty")


def has_output(chunk: dict) -> bool:
    for choice in chunk.get("choices") or []:
        delta = choice.get("delta") or {}
        if delta.get("content") or delta.get("tool_calls") or delta.get("reasoning"):
            return True
        if choice.get("finish_reason"):
            return True
    return False


def milliseconds_since(started: float) -> float:
    return round((time.monotonic() - started) * 1000, 1)
