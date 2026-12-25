"""Everything we know about one request. At the end it becomes one trace."""

import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime

from gateway.auth import TeamContext
from gateway.cache import CacheKey
from gateway.dispatcher import Attempt
from gateway.guardrails import message_text
from gateway.limits import Reservation
from gateway.responses import first_choice
from gateway.routing import CHARACTERS_PER_TOKEN
from shared.pricing import MODELS, cost_inr

PREVIEW_CHARACTERS = 200


@dataclass
class RequestRecord:
    team: TeamContext
    started: float  # when the request arrived, before authentication
    request_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    status: str = "ok"
    status_code: int = 200
    route: str = ""
    prompt: str = ""  # "name v2" if a registry prompt was used
    preview: str = ""
    latency_ms: float = 0.0
    first_token_ms: float | None = None  # streams only
    reported_overhead_ms: float | None = None
    model: str = ""
    attempts: list[Attempt] = field(default_factory=list)

    reservations: list[Reservation] = field(default_factory=list)
    estimated_input_tokens: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost_inr: float = 0.0
    usage_estimated: bool = False

    payload: dict = field(default_factory=dict)  # what we sent, already redacted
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

    def note_question(self, payload: dict) -> None:
        """Keeps the start of the last user message, which is already redacted."""
        questions = [message_text(m) for m in payload["messages"] if m["role"] == "user"]
        if questions:
            self.preview = questions[-1][:PREVIEW_CHARACTERS].replace("\0", "")  # Postgres rejects \0

    def note_first_token(self) -> None:
        self.first_token_ms = self.elapsed_ms()

    def note_end(self) -> None:
        self.latency_ms = self.elapsed_ms()
        if self.reported_overhead_ms is None:  # an error, so no headers were made
            self.reported_overhead_ms = self.overhead_ms()

    def elapsed_ms(self) -> float:
        return round((time.monotonic() - self.started) * 1000, 1)

    def overhead_ms(self) -> float:
        """Time so far that was not spent waiting for a provider."""
        return round(self.elapsed_ms() - sum(attempt.latency_ms for attempt in self.attempts), 1)

    def response_headers(self) -> dict[str, str]:
        self.reported_overhead_ms = self.overhead_ms()
        return {
            "X-Tomato-Request-Id": self.request_id,
            "X-Tomato-Provider": MODELS[self.model].provider,
            "X-Tomato-Model": self.model,
            "X-Tomato-Cache": self.cache_status,
            "X-Tomato-Overhead-Ms": str(self.reported_overhead_ms),
            "X-Tomato-Cost-Inr": f"{self.cost_inr:.6f}",  # 0 for a stream: its cost is not known yet
        }

    def to_trace(self) -> dict:
        """One row of the traces table, as plain JSON values."""
        return {
            "request_id": self.request_id,
            "team_id": self.team.team_id,
            "created_at": self.created_at.isoformat(),
            "route": self.route,
            "provider": MODELS[self.model].provider if self.model else "",
            "model": self.model,
            "prompt": self.prompt,
            "status_code": self.status_code,
            "status": self.status,
            "cache_status": self.cache_status,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "usage_estimated": self.usage_estimated,
            "cost_inr": round(self.cost_inr, 6),
            "latency_ms": self.latency_ms,
            "first_token_ms": self.first_token_ms,
            "overhead_ms": self.reported_overhead_ms,
            "attempts": [asdict(attempt) for attempt in self.attempts],
            "preview": self.preview,
        }
