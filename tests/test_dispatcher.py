import asyncio

import pytest

from gateway import dispatcher as dispatcher_module
from gateway.breaker import CLOSED, OPEN
from gateway.dispatcher import Dispatcher
from gateway.providers.base import ErrorKind
from shared.errors import ApiError
from tests.helpers import ScriptedProvider, error

GROQ_SMALL, GROQ_LARGE, GEMINI = "openai/gpt-oss-20b", "openai/gpt-oss-120b", "gemini-2.5-flash-lite"
MODELS = [GROQ_SMALL, GROQ_LARGE, GEMINI]


@pytest.fixture(autouse=True)
def no_backoff_wait(monkeypatch):
    monkeypatch.setattr(dispatcher_module, "BACKOFF_BASE_SECONDS", 0)


def build(groq_errors=None):
    groq, gemini = ScriptedProvider("groq", groq_errors), ScriptedProvider("gemini")
    return Dispatcher({"groq": groq, "gemini": gemini}), groq, gemini


async def run(dispatcher, chaos=None):
    attempts = []
    model, _ = await dispatcher.complete({}, MODELS, chaos, attempts)
    return model, [attempt.outcome for attempt in attempts]


async def test_retries_once_then_succeeds_on_the_same_model():
    dispatcher, _, _ = build([error(ErrorKind.UNAVAILABLE)])
    assert await run(dispatcher) == (GROQ_SMALL, ["unavailable", "ok"])


async def test_server_errors_fall_back_to_the_next_provider():
    dispatcher, groq, _ = build([error(ErrorKind.UNAVAILABLE)] * 9)
    assert await run(dispatcher) == (GEMINI, ["unavailable", "unavailable", "ok"])
    assert groq.calls == [GROQ_SMALL, GROQ_SMALL]  # the other Groq model is not tried


async def test_timeout_moves_on_without_a_retry():
    dispatcher, _, _ = build([error(ErrorKind.TIMEOUT)])
    assert await run(dispatcher) == (GEMINI, ["timeout", "ok"])


async def test_rate_limit_cools_down_only_that_model():
    dispatcher, _, _ = build([error(ErrorKind.RATE_LIMITED, retry_after=30)])
    assert await run(dispatcher) == (GROQ_LARGE, ["rate_limited", "ok"])
    assert await run(dispatcher) == (GROQ_LARGE, ["cooling_down", "ok"])
    assert dispatcher.breakers["groq"].state == CLOSED


async def test_short_retry_after_is_retried_on_the_same_model():
    dispatcher, _, _ = build([error(ErrorKind.RATE_LIMITED, retry_after=0.01)])
    assert await run(dispatcher) == (GROQ_SMALL, ["rate_limited", "ok"])


async def test_another_provider_may_accept_what_the_first_refused():
    dispatcher, groq, _ = build([error(ErrorKind.BAD_REQUEST)])
    assert await run(dispatcher) == (GEMINI, ["bad_request", "ok"])
    assert groq.calls == [GROQ_SMALL]
    assert dispatcher.breakers["groq"].state == CLOSED


@pytest.mark.parametrize("second_error", [ErrorKind.BAD_REQUEST, ErrorKind.MISCONFIGURED])
async def test_bad_request_is_returned_if_nobody_accepts_it(second_error):
    dispatcher, _, gemini = build([error(ErrorKind.BAD_REQUEST)])
    gemini.errors = [error(second_error)]
    with pytest.raises(ApiError) as raised:
        await run(dispatcher)
    assert raised.value.status_code == 400


async def test_a_model_we_may_not_use_does_not_block_its_provider():
    dispatcher, groq, _ = build([error(ErrorKind.MODEL_REJECTED)])
    assert await run(dispatcher, chaos="gemini") == (GROQ_LARGE, ["model_rejected", "ok"])
    groq.errors = [error(ErrorKind.MODEL_REJECTED)]
    with pytest.raises(ApiError) as raised:  # no fallback: say so, instead of "try again later"
        await dispatcher.complete({}, [GROQ_SMALL], None, [])
    assert (raised.value.status_code, raised.value.code) == (422, "model_rejected")


async def test_everything_failing_gives_503():
    dispatcher, _, gemini = build([error(ErrorKind.UNAVAILABLE)] * 9)
    gemini.errors = [error(ErrorKind.MISCONFIGURED)]
    with pytest.raises(ApiError) as raised:
        await run(dispatcher)
    assert (raised.value.status_code, raised.value.code) == (503, "all_providers_failed")


async def test_waits_briefly_when_every_model_is_rate_limited():
    dispatcher, _, gemini = build([error(ErrorKind.RATE_LIMITED, retry_after=1.1)] * 2)
    gemini.errors = [error(ErrorKind.RATE_LIMITED, retry_after=30)]
    assert await run(dispatcher) == (GROQ_SMALL, ["rate_limited"] * 3 + ["ok"])


async def test_long_cooldown_gives_503_with_the_real_wait():
    dispatcher, groq, _ = build([error(ErrorKind.RATE_LIMITED, retry_after=30)] * 2)
    with pytest.raises(ApiError) as raised:
        await run(dispatcher, chaos="gemini")
    assert raised.value.status_code == 503
    assert raised.value.headers["Retry-After"] == "30"
    assert len(groq.calls) == 2


async def test_open_breaker_skips_the_provider():
    dispatcher, groq, _ = build([error(ErrorKind.UNAVAILABLE)] * 99)
    for _ in range(3):
        await run(dispatcher)
    assert dispatcher.breakers["groq"].state == OPEN
    calls_before = len(groq.calls)
    assert await run(dispatcher) == (GEMINI, ["breaker_open", "ok"])
    assert len(groq.calls) == calls_before


async def test_chaos_falls_back_and_never_touches_the_breaker():
    dispatcher, groq, _ = build()
    for _ in range(10):
        assert await run(dispatcher, chaos="groq") == (GEMINI, ["chaos", "ok"])
    assert groq.calls == []
    assert dispatcher.breakers["groq"].state == CLOSED
    assert await run(dispatcher) == (GROQ_SMALL, ["ok"])


async def test_stream_falls_back_before_the_first_token():
    dispatcher, groq, _ = build()
    groq.fail_after_chunks = 1  # sends only the role, never any content
    attempts = []
    model, stream = await dispatcher.start_stream({}, MODELS, None, attempts)
    assert model == GEMINI
    assert stream.first_chunks[-1]["choices"][0]["delta"]["content"] == "hi"


async def test_stream_with_a_slow_first_token_falls_back(monkeypatch):
    monkeypatch.setattr(dispatcher_module, "FIRST_TOKEN_TIMEOUT_SECONDS", 0.05)
    dispatcher, groq, _ = build()

    async def slow_stream(payload, model):
        await asyncio.sleep(5)
        yield {}

    groq.stream = slow_stream
    attempts = []
    model, _ = await dispatcher.start_stream({}, MODELS, None, attempts)
    assert (model, attempts[0].outcome) == (GEMINI, "timeout")
