"""Everything we know about one request. Logged now; becomes the trace in Phase 3."""

import json
import logging
import time
import uuid
from dataclasses import asdict, dataclass, field

from gateway.auth import TeamContext
from gateway.cache import CacheKey
from gateway.dispatcher import Attempt
from gateway.limits import Reservation
from gateway.responses import first_choice
from gateway.routing import CHARACTERS_PER_TOKEN
from shared.pricing import MODELS, cost_inr

logger = logging.getLogger("gateway")


@dataclass
class RequestRecord:
    team: TeamContext
    started: float  # when the request arrived, before authentication
    request_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    status: str = "ok"
    route: str = ""
    model: str = ""
    attempts: list[Attempt] = field(default_factory=list)

    reservation: Reservation | None = None
    estimated_input_tokens: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost_inr: float = 0.0
    usage_estimated: bool = False

    cache_status: str = "skip"  # hit, miss or skip
    cache_key: CacheKey | None = None

    # The answer. For a stream it is collected chunk by chunk.
    answer_text: str = ""
    finish_reason: str = ""
    stream_usage: dict = field(default_factory=dict)

    def note_response(self, response: dict) -> None:
        choice = first_choice(response)
        self.answer_text = (choice.get("message") or {}).get("content") or ""
        self.finish_reason = choice.get("finish_reason") or ""
        self.add_usage(response.get("usage"))

    def note_chunk(self, chunk: dict) -> None:
        for choice in chunk.get("choices") or []:
            self.answer_text += (choice.get("delta") or {}).get("content") or ""
            self.finish_reason = choice.get("finish_reason") or self.finish_reason
        # Gemini reports a running total on many chunks, so the last one is the correct one.
        self.stream_usage = chunk.get("usage") or self.stream_usage

    def add_usage(self, usage: dict | None) -> None:
        """Adds one provider call. A repaired request has two."""
        if usage:
            input_tokens = usage.get("prompt_tokens") or 0
            # total - prompt also counts reasoning tokens, which some providers leave out of completion.
            total_tokens = usage.get("total_tokens") or 0
            output_tokens = max(usage.get("completion_tokens") or 0, total_tokens - input_tokens)
        else:
            input_tokens = self.estimated_input_tokens
            output_tokens = len(self.answer_text) // CHARACTERS_PER_TOKEN + 1
            self.usage_estimated = True
        self.input_tokens += input_tokens
        self.output_tokens += output_tokens
        self.cost_inr += cost_inr(self.model, input_tokens, output_tokens)

    def overhead_ms(self) -> float:
        """Time so far that was not spent waiting for a provider."""
        total_ms = (time.monotonic() - self.started) * 1000
        return round(total_ms - sum(attempt.latency_ms for attempt in self.attempts), 1)

    def response_headers(self) -> dict[str, str]:
        return {
            "X-Tomato-Request-Id": self.request_id,
            "X-Tomato-Provider": MODELS[self.model].provider,
            "X-Tomato-Model": self.model,
            "X-Tomato-Cache": self.cache_status,
            "X-Tomato-Overhead-Ms": str(self.overhead_ms()),
        }

    def log(self) -> None:
        line = {
            "request_id": self.request_id,
            "team": self.team.team_name,
            "route": self.route,
            "model": self.model,
            "status": self.status,
            "cache": self.cache_status,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "usage_estimated": self.usage_estimated,
            "cost_inr": round(self.cost_inr, 6),
            "total_ms": round((time.monotonic() - self.started) * 1000, 1),
            "attempts": [asdict(attempt) for attempt in self.attempts],
        }
        logger.info(json.dumps(line))
