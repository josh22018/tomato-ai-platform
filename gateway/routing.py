"""Decides which models to try, and in what order."""

import time
from dataclasses import dataclass

from shared.pricing import MODELS, cost_inr

EWMA_WEIGHT = 0.2  # how much one new sample moves the average
LATENCY_EXPIRES_SECONDS = 300
CHARACTERS_PER_TOKEN = 4  # rough average for English
DEFAULT_OUTPUT_TOKENS = 256  # guess used when the client sets no max_tokens


@dataclass(frozen=True)
class RoutePolicy:
    name: str
    strategy: str
    models: list[str]
    shadow_model: str | None = None
    shadow_percent: int = 0


class LatencyTracker:
    """Moving average of latency per model. Streaming (first token) and full responses are kept apart."""

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.samples: dict[tuple[str, bool], tuple[float, float]] = {}  # -> (average, updated_at)

    def record(self, model: str, streaming: bool, seconds: float) -> None:
        previous = self.get(model, streaming)
        average = seconds if previous is None else EWMA_WEIGHT * seconds + (1 - EWMA_WEIGHT) * previous
        self.samples[(model, streaming)] = (average, self.clock())

    def get(self, model: str, streaming: bool) -> float | None:
        average, updated_at = self.samples.get((model, streaming), (None, 0.0))
        if average is None or self.clock() - updated_at > LATENCY_EXPIRES_SECONDS:
            return None
        return average


def estimate_tokens(payload: dict) -> tuple[int, int]:
    """Rough (input, output) token counts, known before the call."""
    characters = sum(len(str(message.get("content") or "")) for message in payload["messages"])
    output = payload.get("max_completion_tokens") or payload.get("max_tokens") or DEFAULT_OUTPUT_TOKENS
    return characters // CHARACTERS_PER_TOKEN + 1, output


def choose_models(
    requested_model: str,
    routes: dict[str, RoutePolicy],
    payload: dict,
    streaming: bool,
    latencies: LatencyTracker,
    available_providers: set[str],
) -> tuple[str, list[str]]:
    """Returns (route name, models in the order to try them)."""
    route = routes.get(requested_model, routes["default"])
    models = sort_models(route, payload, streaming, latencies)

    # A model from our catalogue that is not a route name goes first; the default route is its fallback.
    if requested_model in MODELS and requested_model not in routes:
        models = [requested_model] + [model for model in models if model != requested_model]

    usable = [model for model in models if model in MODELS and MODELS[model].provider in available_providers]
    return route.name, usable


def sort_models(route: RoutePolicy, payload: dict, streaming: bool, latencies: LatencyTracker) -> list[str]:
    known_models = [model for model in route.models if model in MODELS]

    if route.strategy == "fastest":
        # A model with no recent sample counts as 0 seconds, so it is tried and measured.
        return sorted(known_models, key=lambda model: latencies.get(model, streaming) or 0.0)
    if route.strategy == "best_quality":
        return sorted(known_models, key=lambda model: MODELS[model].quality_rank)

    input_tokens, output_tokens = estimate_tokens(payload)
    return sorted(known_models, key=lambda model: cost_inr(model, input_tokens, output_tokens))
