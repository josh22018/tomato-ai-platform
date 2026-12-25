from datetime import date

from gateway.routing import LatencyTracker, RoutePolicy, choose_models
from shared.pricing import usd_prices

GEMINI_BEST, GEMINI_LITE = "gemini-3.8-flash", "gemini-2.5-flash-lite"
GROQ_LARGE, GROQ_SMALL = "openai/gpt-oss-120b", "openai/gpt-oss-20b"
ALL_MODELS = [GEMINI_BEST, GROQ_LARGE, GEMINI_LITE, GROQ_SMALL]
PAYLOAD = {"messages": [{"role": "user", "content": "hello"}]}


def choose(strategy="cheapest", requested="auto", latencies=None, providers=("groq", "gemini")):
    routes = {"default": RoutePolicy("default", strategy, ALL_MODELS)}
    return choose_models(requested, routes, PAYLOAD, False, latencies or LatencyTracker(), set(providers))


def test_cheapest():
    assert choose("cheapest")[1] == [GROQ_SMALL, GEMINI_LITE, GROQ_LARGE, GEMINI_BEST]


def test_best_quality():
    assert choose("best_quality")[1] == ALL_MODELS


def test_fastest_uses_recent_latency():
    latencies = LatencyTracker()
    for model, seconds in [(GEMINI_BEST, 0.9), (GROQ_LARGE, 0.3), (GEMINI_LITE, 0.5), (GROQ_SMALL, 0.1)]:
        latencies.record(model, False, seconds)
    assert choose("fastest", latencies=latencies)[1] == [GROQ_SMALL, GROQ_LARGE, GEMINI_LITE, GEMINI_BEST]


def test_ewma_moves_by_20_percent_and_expires():
    now = [0.0]
    latencies = LatencyTracker(clock=lambda: now[0])
    latencies.record("m", True, 1.0)
    latencies.record("m", True, 2.0)
    assert abs(latencies.get("m", True) - 1.2) < 1e-9
    assert latencies.get("m", False) is None  # streaming and full responses are separate
    now[0] = 301
    assert latencies.get("m", True) is None


def test_known_model_goes_first_with_the_route_as_fallback():
    assert choose(requested=GEMINI_BEST)[1] == [GEMINI_BEST, GROQ_SMALL, GEMINI_LITE, GROQ_LARGE]


def test_unknown_model_uses_the_default_route():
    assert choose(requested="gpt-9") == choose(requested="auto")


def test_route_name_as_model():
    routes = {
        "default": RoutePolicy("default", "cheapest", ALL_MODELS),
        "support": RoutePolicy("support", "best_quality", [GROQ_SMALL, GEMINI_LITE]),
    }
    result = choose_models("support", routes, PAYLOAD, False, LatencyTracker(), {"groq", "gemini"})
    assert result == ("support", [GEMINI_LITE, GROQ_SMALL])


def test_disabled_provider_is_left_out():
    assert choose(providers=["gemini"])[1] == [GEMINI_LITE, GEMINI_BEST]


def test_announced_price_change_applies_by_itself():
    assert usd_prices(GEMINI_BEST, date(2026, 12, 31)) == (0.75, 3.75)
    assert usd_prices(GEMINI_BEST, date(2027, 1, 1)) == (1.50, 7.50)
    assert usd_prices(GROQ_SMALL, date(2027, 1, 1)) == (0.17, 0.36)
